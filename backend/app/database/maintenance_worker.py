"""Retention maintenance worker (R6): scheduler, job locks, status, health check.

Chalane ka tareeka (Compose profile `maintenance`, service `maintenance-worker`):
    python -m app.database.maintenance_worker once [--apply]   ek cycle, phir exit
    python -m app.database.maintenance_worker loop [--apply]   har interval par cycle
    python -m app.database.maintenance_worker health           status file dekhta hai
    python -m app.database.maintenance_worker status           status file print

Bina --apply kuch nahi badalta (sirf ginti), jaise purge_audit. Naya infrastructure
nahi: ek chhota process, ek Postgres role (app_maintenance), koi HTTP port nahi, isliye
tenant users ya API se isse kuch chalane ka raasta hi nahi.

Job-level lock: har job `pg_try_advisory_lock` (session lock) leti hai. Lock nahi
mila (doosra worker chal raha hai) to job skip hoti hai; process mar jaye to
connection ke saath lock apne aap chhut jata hai. Overlapping run nahi hota.

Recovery: har unit ek transaction hai, isliye beech me kill hone par kuch aadha nahi
bachta; agla cycle wahin se uthata hai. Status file me "running" mila to naye start
par use `interrupted` likha jata hai. Status file me sirf ginti aur timestamps hain.
"""

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.exc import SQLAlchemyError

from app.config import MaintenanceSettings
from app.database import (
    purge_audit,
    purge_conversations,
    purge_idempotency,
    purge_leads,
)
from app.database.retention import JobResult, RetentionError, TenantResult, log_job
from app.database.session import build_maintenance_database_url
from app.logging_config import configure_logging

logger = logging.getLogger("app.maintenance")

LOCK_NAMESPACE = 0x52360000  # "R6"; advisory lock ka pehla int, doosra job ka number
DEFAULT_MAX_AGE_FACTOR = 3  # health: cycle itne interval se purani ho to unhealthy
UNHEALTHY_AFTER_FAILURES = 3

Runner = Callable[..., JobResult]


@dataclass(frozen=True)
class Job:
    name: str
    lock_id: int
    runner: Runner


def _audit_runner(
    engine: Engine,
    *,
    apply: bool,
    batch: int,
    max_per_tenant: int,
    should_stop: Callable[[], bool],
) -> JobResult:
    """Existing purge_audit (365 din floor) ko isi result shape me wrap karta hai."""
    del max_per_tenant  # purge_audit apni batch-loop se chalta hai
    try:
        old = purge_audit.purge(engine, apply=apply, batch=batch)
    except purge_audit.PurgeError as exc:
        raise RetentionError(str(exc)) from None
    run = JobResult(job="audit", run_id=old.run_id, apply=apply)
    for tenant in old.tenants:
        run.tenants.append(
            TenantResult(
                tenant.tenant_id,
                examined=tenant.expired,
                deleted=tenant.deleted,
                error=tenant.error,
            )
        )
    return run


JOBS: tuple[Job, ...] = (
    Job("idempotency", 1, purge_idempotency.purge),
    Job("conversations", 2, purge_conversations.purge),
    Job("leads", 3, purge_leads.purge),
)
AUDIT_JOB = Job("audit", 4, _audit_runner)


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


class StatusFile:
    """Worker ki halat ek chhoti JSON file me (atomic). Koi personal data nahi."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"version": 1, "jobs": {}, "running": None}
        if not isinstance(data, dict):
            return {"version": 1, "jobs": {}, "running": None}
        data.setdefault("jobs", {})
        data.setdefault("running", None)
        return data

    def save(self, data: dict[str, Any]) -> None:
        data["updated_at"] = now_iso()
        temp = self.path.with_name(self.path.name + ".tmp")
        try:
            temp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
            os.replace(temp, self.path)
        except OSError as error:
            # Status na likh paye to bhi job nahi rukti.
            logger.error("status file not written: %s", type(error).__name__)

    def recover(self) -> bool:
        """Pichla run beech me mara ho ("running" bacha) to use interrupted likho."""
        data = self.load()
        running = data.get("running")
        if not running:
            return False
        entry = data["jobs"].setdefault(running["job"], {})
        entry["last_outcome"] = "interrupted"
        entry["last_failure_at"] = now_iso()
        entry["consecutive_failures"] = int(entry.get("consecutive_failures", 0)) + 1
        data["running"] = None
        self.save(data)
        logger.warning(
            "previous maintenance run was interrupted",
            extra={"job": running["job"], "outcome": "interrupted"},
        )
        return True


def _try_lock(engine: Engine, job: Job) -> Any:
    """Job ka advisory lock. Connection (lock ke saath) ya None agar lock nahi mila."""
    conn = engine.connect()
    try:
        got = conn.execute(
            text("SELECT pg_try_advisory_lock(:ns, :job)"),
            {"ns": LOCK_NAMESPACE, "job": job.lock_id},
        ).scalar_one()
        conn.commit()  # transaction band; session lock connection ke saath rehta hai
    except SQLAlchemyError:
        conn.close()
        raise
    if not got:
        conn.close()
        return None
    return conn


def _unlock(conn: Any, job: Job) -> None:
    try:
        conn.execute(
            text("SELECT pg_advisory_unlock(:ns, :job)"),
            {"ns": LOCK_NAMESPACE, "job": job.lock_id},
        )
        conn.commit()
    except SQLAlchemyError:
        pass  # connection band hone par lock waise bhi chhut jata hai
    finally:
        conn.close()


def run_job_locked(
    engine: Engine,
    job: Job,
    status: StatusFile,
    *,
    apply: bool,
    batch: int,
    max_per_tenant: int,
    should_stop: Callable[[], bool],
) -> str:
    """Ek job lock ke saath chalata hai, status likhta hai, outcome lautata hai."""
    data = status.load()
    entry: dict[str, Any] = data["jobs"].setdefault(job.name, {})
    started = time.monotonic()
    try:
        conn = _try_lock(engine, job)
    except SQLAlchemyError as error:
        return _finish(
            status, job, entry, "failed", started, None, type(error).__name__
        )
    if conn is None:
        logger.info(
            "maintenance job skipped, lock held elsewhere",
            extra={"job": job.name, "outcome": "skipped_locked"},
        )
        return _finish(status, job, entry, "skipped_locked", started, None, None)
    data["running"] = {"job": job.name, "since": now_iso()}
    entry["last_started_at"] = data["running"]["since"]
    status.save(data)
    run: JobResult | None = None
    error_name: str | None = None
    try:
        run = job.runner(
            engine,
            apply=apply,
            batch=batch,
            max_per_tenant=max_per_tenant,
            should_stop=should_stop,
        )
    except (RetentionError, SQLAlchemyError) as error:
        error_name = type(error).__name__
    except Exception as error:  # noqa: BLE001 - ek job ka bug poore worker ko na girae
        error_name = type(error).__name__
        logger.error(
            "maintenance job crashed",
            extra={"job": job.name, "outcome": error_name},
        )
    finally:
        _unlock(conn, job)
    if run is not None:
        log_job(run, "maintenance job finished")
    outcome = "failed" if error_name or (run and run.failed) else "success"
    if run is not None and run.stopped and outcome == "success":
        outcome = "stopped"
    return _finish(status, job, entry, outcome, started, run, error_name)


def _finish(
    status: StatusFile,
    job: Job,
    entry: dict[str, Any],
    outcome: str,
    started: float,
    run: JobResult | None,
    error: str | None,
) -> str:
    data = status.load()
    data["running"] = None
    entry = data["jobs"].setdefault(job.name, entry)
    entry["last_outcome"] = outcome
    entry["last_finished_at"] = now_iso()
    entry["last_duration_s"] = round(time.monotonic() - started, 3)
    entry["error"] = error
    if run is not None:
        entry.update(
            examined=run.examined,
            processed=run.processed,
            deleted=run.deleted,
            skipped=run.skipped,
            failed=run.failed,
            apply=run.apply,
        )
    if outcome in ("success", "stopped"):
        entry["last_success_at"] = entry["last_finished_at"]
        entry["consecutive_failures"] = 0
    elif outcome == "failed":
        entry["last_failure_at"] = entry["last_finished_at"]
        entry["consecutive_failures"] = int(entry.get("consecutive_failures", 0)) + 1
    status.save(data)
    return outcome


def run_cycle(
    engine: Engine,
    settings: MaintenanceSettings,
    status: StatusFile,
    *,
    apply: bool,
    should_stop: Callable[[], bool] = lambda: False,
) -> dict[str, str]:
    jobs = list(JOBS)
    if settings.maintenance_audit_purge_enabled:
        jobs.append(AUDIT_JOB)
    outcomes: dict[str, str] = {}
    for job in jobs:
        if should_stop():
            break
        outcomes[job.name] = run_job_locked(
            engine,
            job,
            status,
            apply=apply,
            batch=settings.maintenance_batch_size,
            max_per_tenant=settings.maintenance_max_per_tenant,
            should_stop=should_stop,
        )
    data = status.load()
    data["last_cycle_at"] = now_iso()
    data["apply"] = apply
    status.save(data)
    return outcomes


def run_forever(
    engine: Engine,
    settings: MaintenanceSettings,
    status: StatusFile,
    stop: threading.Event,
    *,
    apply: bool,
) -> None:
    status.recover()
    logger.info(
        "maintenance worker started",
        extra={"outcome": "apply" if apply else "dry_run"},
    )
    while not stop.is_set():
        run_cycle(engine, settings, status, apply=apply, should_stop=stop.is_set)
        stop.wait(settings.maintenance_interval_seconds)
    logger.info("maintenance worker stopped", extra={"outcome": "shutdown"})


def check_health(
    status: StatusFile, *, max_age_seconds: float, now: datetime | None = None
) -> tuple[bool, str]:
    """Healthy: cycle taaza hai aur koi job lagatar fail nahi ho rahi."""
    if not status.path.exists():
        return False, "no status file"
    data = status.load()
    stamp = data.get("last_cycle_at")
    if not stamp:
        return False, "no completed cycle yet"
    age = ((now or datetime.now(UTC)) - datetime.fromisoformat(stamp)).total_seconds()
    if age > max_age_seconds:
        return False, f"last cycle {int(age)}s ago"
    for name, entry in data["jobs"].items():
        if int(entry.get("consecutive_failures", 0)) >= UNHEALTHY_AFTER_FAILURES:
            return False, f"job {name} keeps failing"
    return True, "ok"


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="retention maintenance worker")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("once", "loop"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--apply", action="store_true", help="change data")
    sub.add_parser("health")
    sub.add_parser("status")
    args = parser.parse_args(arguments)
    settings = MaintenanceSettings()  # pyright: ignore[reportCallIssue]
    status = StatusFile(settings.maintenance_status_file)
    if args.command == "status":
        print(json.dumps(status.load(), sort_keys=True, indent=2))
        return 0
    if args.command == "health":
        ok, reason = check_health(
            status,
            max_age_seconds=settings.maintenance_interval_seconds
            * DEFAULT_MAX_AGE_FACTOR,
        )
        print(("healthy" if ok else "unhealthy") + f": {reason}")
        return 0 if ok else 1
    password = settings.app_maintenance_password
    configure_logging("INFO", secrets=[password.get_secret_value()] if password else [])
    try:
        url = build_maintenance_database_url(settings)
    except ValueError as exc:
        print(f"maintenance worker failed: {exc}", file=sys.stderr)
        return 2
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        if args.command == "once":
            status.recover()
            outcomes = run_cycle(engine, settings, status, apply=args.apply)
            print(json.dumps(outcomes, sort_keys=True))
            return 1 if "failed" in outcomes.values() else 0
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda _s, _f: stop.set())
        run_forever(engine, settings, status, stop, apply=args.apply)
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
