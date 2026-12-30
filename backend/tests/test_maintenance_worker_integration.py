"""R6: maintenance worker (lock, status, recovery, health, CLI) on real Postgres 16."""

import json
import os
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, text

from app.config import BootstrapSettings, MaintenanceSettings
from app.database import maintenance_worker as mw
from app.database.retention import JobResult, RetentionError
from app.database.session import build_database_url, build_maintenance_database_url
from tests.test_retention_integration import (
    audit,
    conversation,
    count,
    idem,
    lead,
    tenants,  # noqa: F401  (fixture)
    wipe,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    engine = create_engine(build_database_url(BootstrapSettings(_env_file=None)))  # pyright: ignore[reportCallIssue]
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def maintenance() -> Iterator[Engine]:
    settings = MaintenanceSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_maintenance_database_url(settings), pool_size=8)
    yield engine
    engine.dispose()


@pytest.fixture
def status(tmp_path: Path) -> mw.StatusFile:
    return mw.StatusFile(tmp_path / "status.json")


def make_settings(**overrides: Any) -> MaintenanceSettings:
    return MaintenanceSettings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue]


def test_wipe_helper_is_importable() -> None:
    assert callable(wipe)


def test_cycle_runs_all_jobs_and_records_status(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    status: mw.StatusFile,
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conversation(conn, a, 300)
        lead(conn, a, 500)
        idem(conn, a, conversation(conn, a, 1, messages=0), expired=True)
    outcomes = mw.run_cycle(maintenance, make_settings(), status, apply=True)
    assert outcomes == {
        "idempotency": "success",
        "conversations": "success",
        "leads": "success",
    }
    data = status.load()
    assert data["running"] is None and data["apply"] is True
    jobs = data["jobs"]
    assert jobs["idempotency"]["deleted"] == 1
    assert jobs["conversations"]["processed"] == 1
    assert jobs["leads"]["processed"] == 1
    for entry in jobs.values():
        assert entry["last_success_at"] and entry["consecutive_failures"] == 0
        assert entry["last_duration_s"] >= 0 and entry["error"] is None
    assert count(superuser, "idempotency_keys", a) == 0
    assert mw.check_health(status, max_age_seconds=60) == (True, "ok")
    assert "SIGNAL" not in status.path.read_text()


def test_dry_run_cycle_changes_nothing(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    status: mw.StatusFile,
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conversation(conn, a, 300)
    mw.run_cycle(maintenance, make_settings(), status, apply=False)
    assert count(superuser, "messages", a) == 2
    assert status.load()["apply"] is False


def test_audit_purge_is_off_by_default_and_opt_in(
    maintenance: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    status: mw.StatusFile,
) -> None:
    assert "audit" not in mw.run_cycle(
        maintenance, make_settings(), status, apply=False
    )
    enabled = make_settings(maintenance_audit_purge_enabled=True)
    outcomes = mw.run_cycle(maintenance, enabled, status, apply=True)
    assert outcomes["audit"] == "success"


def test_audit_runner_wraps_purge_errors(maintenance: Engine) -> None:
    dead = create_engine("postgresql+psycopg://app_maintenance:x@127.0.0.1:1/none")
    with pytest.raises(RetentionError, match="cannot list tenants"):
        mw._audit_runner(
            dead, apply=True, batch=10, max_per_tenant=10, should_stop=lambda: False
        )


def test_overlapping_run_is_refused_by_the_job_lock(
    maintenance: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    status: mw.StatusFile,
) -> None:
    job = mw.JOBS[1]
    holder = maintenance.connect()
    got = holder.execute(
        text("SELECT pg_try_advisory_lock(:n, :j)"),
        {"n": mw.LOCK_NAMESPACE, "j": job.lock_id},
    ).scalar_one()
    assert got is True
    try:
        outcome = mw.run_job_locked(
            maintenance,
            job,
            status,
            apply=True,
            batch=10,
            max_per_tenant=10,
            should_stop=lambda: False,
        )
    finally:
        holder.execute(
            text("SELECT pg_advisory_unlock(:n, :j)"),
            {"n": mw.LOCK_NAMESPACE, "j": job.lock_id},
        )
        holder.close()
    assert outcome == "skipped_locked"
    assert status.load()["jobs"][job.name]["last_outcome"] == "skipped_locked"
    # Ab lock free hai: wahi job chal jati hai (crash ke baad bhi lock nahi atakta).
    again = mw.run_job_locked(
        maintenance,
        job,
        status,
        apply=False,
        batch=10,
        max_per_tenant=10,
        should_stop=lambda: False,
    )
    assert again == "success"


def test_two_cycles_at_once_never_run_the_same_job_together(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    tmp_path: Path,
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        for _ in range(15):
            conversation(conn, a, 300, messages=2)
    outcomes: list[dict[str, str]] = []

    def worker(index: int) -> None:
        file = mw.StatusFile(tmp_path / f"s{index}.json")
        outcomes.append(mw.run_cycle(maintenance, make_settings(), file, apply=True))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(v in ("success", "skipped_locked") for o in outcomes for v in o.values())
    assert count(superuser, "conversations", a, "status = 'purged'") == 15
    assert count(superuser, "messages", a) == 0
    assert len(audit(superuser, a, "conversations.purge")) >= 1


def test_job_failure_is_visible_and_counted(
    maintenance: Engine,
    status: mw.StatusFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_a: object, **_k: object) -> JobResult:
        raise RuntimeError("secret internals")

    broken = mw.Job("broken", 9, boom)
    for expected in (1, 2, 3):
        assert (
            mw.run_job_locked(
                maintenance,
                broken,
                status,
                apply=True,
                batch=1,
                max_per_tenant=1,
                should_stop=lambda: False,
            )
            == "failed"
        )
        entry = status.load()["jobs"]["broken"]
        assert entry["consecutive_failures"] == expected
        assert entry["error"] == "RuntimeError"  # sirf type, message nahi
    assert "secret internals" not in status.path.read_text()
    status_data = status.load()
    status_data["last_cycle_at"] = mw.now_iso()
    status.save(status_data)
    ok, reason = mw.check_health(status, max_age_seconds=60)
    assert not ok and "broken keeps failing" in reason


def test_retention_error_and_database_error_are_failures_not_crashes(
    status: mw.StatusFile,
) -> None:
    dead = create_engine("postgresql+psycopg://app_maintenance:x@127.0.0.1:1/none")
    outcome = mw.run_job_locked(
        dead,
        mw.JOBS[0],
        status,
        apply=True,
        batch=1,
        max_per_tenant=1,
        should_stop=lambda: False,
    )
    assert outcome == "failed"
    assert status.load()["jobs"]["idempotency"]["error"] == "OperationalError"

    def refused(*_a: object, **_k: object) -> JobResult:
        raise RetentionError("cannot list tenants: X")

    live = create_engine(
        build_maintenance_database_url(MaintenanceSettings(_env_file=None))  # pyright: ignore[reportCallIssue]
    )
    try:
        got = mw.run_job_locked(
            live,
            mw.Job("refused", 8, refused),
            status,
            apply=True,
            batch=1,
            max_per_tenant=1,
            should_stop=lambda: False,
        )
    finally:
        live.dispose()
    assert got == "failed"
    assert status.load()["jobs"]["refused"]["error"] == "RetentionError"


def test_stopped_job_is_reported_as_stopped(
    maintenance: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    status: mw.StatusFile,
) -> None:
    out = mw.run_job_locked(
        maintenance,
        mw.JOBS[0],
        status,
        apply=False,
        batch=1,
        max_per_tenant=1,
        should_stop=lambda: True,
    )
    assert out == "stopped"
    assert status.load()["jobs"]["idempotency"]["consecutive_failures"] == 0


def test_interrupted_run_is_recovered_on_restart_and_work_resumes(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    status: mw.StatusFile,
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conversation(conn, a, 300)
    # Pichla process kill hua: status me "running" bacha hai.
    status.save(
        {
            "version": 1,
            "jobs": {"conversations": {"consecutive_failures": 0}},
            "running": {"job": "conversations", "since": mw.now_iso()},
        }
    )
    assert status.recover() is True
    entry = status.load()["jobs"]["conversations"]
    assert entry["last_outcome"] == "interrupted"
    assert entry["consecutive_failures"] == 1
    assert status.load()["running"] is None
    assert status.recover() is False  # dobara kuch nahi
    mw.run_cycle(maintenance, make_settings(), status, apply=True)
    assert count(superuser, "conversations", a, "status = 'purged'") == 1
    assert status.load()["jobs"]["conversations"]["consecutive_failures"] == 0


def test_status_file_is_robust_to_garbage_and_unwritable_paths(tmp_path: Path) -> None:
    bad = mw.StatusFile(tmp_path / "bad.json")
    bad.path.write_text("not json")
    assert bad.load()["jobs"] == {}
    bad.path.write_text("[1, 2]")
    assert bad.load()["jobs"] == {}
    nowhere = mw.StatusFile(tmp_path / "missing-dir" / "s.json")
    nowhere.save({"jobs": {}})  # sirf log, exception nahi
    assert not nowhere.path.exists()


def test_health_check_states(tmp_path: Path) -> None:
    file = mw.StatusFile(tmp_path / "h.json")
    assert mw.check_health(file, max_age_seconds=60) == (False, "no status file")
    file.save({"jobs": {}, "running": None})
    assert mw.check_health(file, max_age_seconds=60) == (
        False,
        "no completed cycle yet",
    )
    data = file.load()
    data["last_cycle_at"] = (datetime.now(UTC) - timedelta(seconds=500)).isoformat()
    file.save(data)
    ok, reason = mw.check_health(file, max_age_seconds=60)
    assert not ok and "last cycle" in reason
    ok, _ = mw.check_health(
        file, max_age_seconds=60, now=datetime.now(UTC) - timedelta(seconds=480)
    )
    assert ok


def test_loop_runs_a_cycle_then_stops_gracefully(
    maintenance: Engine, status: mw.StatusFile
) -> None:
    stop = threading.Event()
    thread = threading.Thread(
        target=mw.run_forever,
        args=(maintenance, make_settings(), status, stop),
        kwargs={"apply": False},
    )
    thread.start()
    deadline = time.monotonic() + 20
    while "last_cycle_at" not in status.load() and time.monotonic() < deadline:
        time.sleep(0.05)
    stop.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert "last_cycle_at" in status.load()


def test_cli_once_status_and_health(
    tenants: tuple[UUID, UUID],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "cli.json"
    monkeypatch.setenv("MAINTENANCE_STATUS_FILE", str(path))
    monkeypatch.setenv("MAINTENANCE_INTERVAL_SECONDS", "60")
    assert mw.main(["health"]) == 1
    assert "unhealthy" in capsys.readouterr().out
    assert mw.main(["once"]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {
        "conversations": "success",
        "idempotency": "success",
        "leads": "success",
    }
    assert mw.main(["health"]) == 0
    assert "healthy: ok" in capsys.readouterr().out
    assert mw.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["apply"] is False
    assert os.environ["APP_MAINTENANCE_PASSWORD"] not in path.read_text()


def test_cli_loop_stops_on_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MAINTENANCE_STATUS_FILE", str(tmp_path / "loop.json"))
    monkeypatch.setenv("MAINTENANCE_INTERVAL_SECONDS", "60")
    captured: dict[Any, Any] = {}
    real_signal = mw.signal.signal

    def spy(sig: int, handler: Any) -> Any:
        captured[sig] = handler
        return real_signal(sig, handler)

    monkeypatch.setattr(mw.signal, "signal", spy)
    results: list[int] = []
    thread = threading.Thread(target=lambda: results.append(mw.main(["loop"])))
    # signal.signal sirf main thread me chalta hai: handler capture ke liye alag path.
    monkeypatch.setattr(mw.signal, "signal", lambda s, h: captured.__setitem__(s, h))
    thread.start()
    deadline = time.monotonic() + 20
    while not captured and time.monotonic() < deadline:
        time.sleep(0.05)
    captured[mw.signal.SIGTERM](mw.signal.SIGTERM, None)
    thread.join(timeout=15)
    assert results == [0]


def test_cli_without_password_exits_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MAINTENANCE_STATUS_FILE", str(tmp_path / "x.json"))

    def refuse(_s: object) -> None:
        raise ValueError("APP_MAINTENANCE_PASSWORD is not set")

    monkeypatch.setattr(mw, "build_maintenance_database_url", refuse)
    assert mw.main(["once"]) == 2
    assert "APP_MAINTENANCE_PASSWORD" in capsys.readouterr().err


def test_cli_once_exits_1_when_a_job_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MAINTENANCE_STATUS_FILE", str(tmp_path / "f.json"))
    dead = "postgresql+psycopg://app_maintenance:x@127.0.0.1:1/none"
    monkeypatch.setattr(mw, "build_maintenance_database_url", lambda _s: dead)
    assert mw.main(["once", "--apply"]) == 1


def test_there_is_no_http_surface_for_maintenance() -> None:
    from app.main import app  # noqa: PLC0415

    paths = [getattr(r, "path", "") for r in app.routes]
    assert not [p for p in paths if "maint" in p or "purge" in p or "retention" in p]


# --- R6 hardening: runtime behaviour (dry-run default, --apply, SIGTERM, locks) ---


def seed_old(superuser: Engine, tenant: UUID) -> UUID:
    with superuser.begin() as conn:
        return conversation(conn, tenant, 300)


def conversation_purged(superuser: Engine, conv: UUID) -> bool:
    with superuser.connect() as conn:
        return bool(
            conn.execute(
                text("SELECT status = 'purged' FROM conversations WHERE id = :i"),
                {"i": conv},
            ).scalar_one()
        )


def advisory_locks(superuser: Engine) -> int:
    with superuser.connect() as conn:
        return int(
            conn.execute(
                text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                    "AND classid = :ns"
                ),
                {"ns": mw.LOCK_NAMESPACE},
            ).scalar_one()
        )


def test_cli_without_apply_is_a_dry_run_and_apply_is_required(
    superuser: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, _ = tenants
    old = seed_old(superuser, a)
    monkeypatch.setenv("MAINTENANCE_STATUS_FILE", str(tmp_path / "s.json"))
    assert mw.main(["once"]) == 0
    assert not conversation_purged(superuser, old)
    assert audit(superuser, a, "conversations.purge") == []
    assert advisory_locks(superuser) == 0
    assert mw.main(["once", "--apply"]) == 0
    assert conversation_purged(superuser, old)
    assert advisory_locks(superuser) == 0


def test_apply_flag_defaults_to_false_for_once_and_loop() -> None:
    import argparse

    from app.database import maintenance_worker

    parser_calls: list[argparse.Namespace] = []
    real = argparse.ArgumentParser.parse_args

    def spy(self: argparse.ArgumentParser, args: Any = None, ns: Any = None) -> Any:
        parsed = real(self, args, ns)
        parser_calls.append(parsed)
        return parsed

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(argparse.ArgumentParser, "parse_args", spy)
        mp.setattr(maintenance_worker, "run_forever", lambda *a, **k: None)
        mp.setattr(maintenance_worker, "run_cycle", lambda *a, **k: {})
        assert maintenance_worker.main(["loop"]) == 0
        assert maintenance_worker.main(["once"]) == 0
    assert [c.apply for c in parser_calls] == [False, False]


def test_loop_subprocess_runs_a_cycle_exits_cleanly_on_sigterm_and_releases_locks(
    superuser: Engine,
    tenants: tuple[UUID, UUID],  # noqa: F811
    tmp_path: Path,
) -> None:
    import signal
    import subprocess
    import sys

    a, _ = tenants
    old = seed_old(superuser, a)
    status_file = tmp_path / "status.json"
    env = {
        **os.environ,
        "MAINTENANCE_STATUS_FILE": str(status_file),
        "MAINTENANCE_INTERVAL_SECONDS": "3600",
    }
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "app.database.maintenance_worker", "loop"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if status_file.exists() and json.loads(
                status_file.read_text(encoding="utf-8")
            ).get("last_cycle_at"):
                break
            time.sleep(0.2)
        else:
            pytest.fail("worker never finished a cycle")
        health = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "app.database.maintenance_worker", "health"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert health.returncode == 0, health.stdout
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert not conversation_purged(superuser, old)  # `loop` bina --apply = dry run
    assert advisory_locks(superuser) == 0
    assert audit(superuser, a, "conversations.purge") == []
