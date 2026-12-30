"""Purani leads anonymize karna aur purane lead_events hatana (R6).

Chalane ka tareeka: python -m app.database.purge_leads            (sirf ginti)
                    python -m app.database.purge_leads --apply    (asli kaam)

Policy (approved design, decisions D9/S-4/S-5):
- Lead `created_at` se 365 din baad anonymize hoti hai: sab encrypted PII
  (name/email/phone), dono blind index aur key ids NULL, status 'anonymized',
  `anonymized_at` set. Row aur consent evidence rehte hain (consent kabhi nahi
  hatta). PII sirf in columns me hai, isliye plaintext ya recoverable kuch nahi bachta.
- `lead_events` anonymization ke 365 din baad hatte hain (trigger door
  `app.lead_purge`). Anonymization ka apna event `anonymized` (actor maintenance)
  usi statement me likha jata hai, isliye lead aur uska event saath aate hain.
- 365 din = fixed interval '365 days' database ke timestamptz par: time zone ya
  leap year se cutoff nahi khisakta.
Har batch ek transaction. Dobara chalana safe: anonymized rows ko phir nahi chhoota.
"""

import argparse
import logging
import sys
from collections.abc import Callable, Sequence

from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.orm import Session

from app.config import MaintenanceSettings
from app.database.retention import (
    DEFAULT_BATCH,
    DEFAULT_MAX_PER_TENANT,
    JobResult,
    Params,
    RetentionError,
    TenantResult,
    log_job,
    record_run,
    run_job,
    start_transaction,
)
from app.database.session import build_maintenance_database_url
from app.logging_config import configure_logging

logger = logging.getLogger("app.maintenance")

JOB = "leads"
ANONYMIZE_ACTION = "leads.anonymize"
EVENTS_ACTION = "lead_events.purge"
LEAD_RETENTION_DAYS = 365
EVENT_RETENTION_DAYS = 365

COUNT_LEADS = (
    "SELECT count(*) FROM leads WHERE tenant_id = :tenant_id "
    "AND status <> 'anonymized' AND created_at < now() - interval '365 days'"
)
COUNT_EVENTS = (
    "SELECT count(*) FROM lead_events e JOIN leads l "
    "ON l.tenant_id = e.tenant_id AND l.id = e.lead_id "
    "WHERE e.tenant_id = :tenant_id AND l.status = 'anonymized' "
    "AND l.anonymized_at < now() - interval '365 days'"
)
# Ek hi statement: lead anonymize + uska event. SKIP LOCKED se do worker ek lead par
# nahi ladte; PII columns NULL (guard trigger sirf non-NULL -> NULL deta hai).
ANONYMIZE_BATCH = (
    "WITH picked AS (SELECT id FROM leads WHERE tenant_id = :tenant_id "
    "AND status <> 'anonymized' AND created_at < now() - interval '365 days' "
    "ORDER BY created_at, id LIMIT :batch FOR UPDATE SKIP LOCKED), "
    "done AS (UPDATE leads l SET name_ciphertext = NULL, email_ciphertext = NULL, "
    "phone_ciphertext = NULL, email_blind_index = NULL, phone_blind_index = NULL, "
    "key_id = NULL, blind_index_key_id = NULL, status = 'anonymized', "
    "anonymized_at = now(), updated_at = now() FROM picked p "
    "WHERE l.tenant_id = :tenant_id AND l.id = p.id RETURNING l.id) "
    "INSERT INTO lead_events (tenant_id, lead_id, event_type, detail, actor_type, "
    "created_at) SELECT :tenant_id, id, 'anonymized', '{}'::jsonb, 'maintenance', "
    "now() FROM done"
)
DELETE_EVENTS = (
    "DELETE FROM lead_events WHERE id IN (SELECT e.id FROM lead_events e "
    "JOIN leads l ON l.tenant_id = e.tenant_id AND l.id = e.lead_id "
    "WHERE e.tenant_id = :tenant_id AND l.status = 'anonymized' "
    "AND l.anonymized_at < now() - interval '365 days' "
    "ORDER BY e.id LIMIT :batch)"
)


def purge(
    engine: Engine,
    *,
    apply: bool,
    batch: int = DEFAULT_BATCH,
    max_per_tenant: int = DEFAULT_MAX_PER_TENANT,
    should_stop: Callable[[], bool] = lambda: False,
) -> JobResult:
    return run_job(
        engine,
        JOB,
        _purge_tenant,
        apply=apply,
        batch=batch,
        max_per_tenant=max_per_tenant,
        should_stop=should_stop,
    )


def _purge_tenant(engine: Engine, result: TenantResult, params: Params) -> None:
    if not params.apply:
        with Session(engine) as session:
            start_transaction(session, result.tenant_id)
            ids = {"tenant_id": result.tenant_id}
            leads = int(session.execute(text(COUNT_LEADS), ids).scalar_one())
            events = int(session.execute(text(COUNT_EVENTS), ids).scalar_one())
            session.rollback()
        result.examined = leads + events
        return
    try:
        _anonymize(engine, result, params)
        _delete_events(engine, result, params)
    finally:
        # Beech me fail bhi ho to jo ho chuka, uska record likho.
        for action, resource, processed, deleted in (
            (ANONYMIZE_ACTION, "leads", result.processed, 0),
            (EVENTS_ACTION, "lead_events", 0, result.deleted),
        ):
            record_run(
                engine,
                TenantResult(
                    result.tenant_id,
                    examined=processed + deleted,
                    processed=processed,
                    deleted=deleted,
                ),
                params,
                action=action,
                resource_type=resource,
                detail={"retention_days": LEAD_RETENTION_DAYS},
            )


def _anonymize(engine: Engine, result: TenantResult, params: Params) -> None:
    total = 0
    while total < params.max_per_tenant and not params.should_stop():
        limit = min(params.batch, params.max_per_tenant - total)
        with Session(engine) as session:
            start_transaction(session, result.tenant_id)
            done = (
                session.connection()
                .execute(
                    text(ANONYMIZE_BATCH),
                    {"tenant_id": result.tenant_id, "batch": limit},
                )
                .rowcount
            )
            session.commit()
        total += done
        result.examined += done
        result.processed += done
        if done < limit:
            break


def _delete_events(engine: Engine, result: TenantResult, params: Params) -> None:
    total = 0
    while total < params.max_per_tenant and not params.should_stop():
        limit = min(params.batch, params.max_per_tenant - total)
        with Session(engine) as session:
            start_transaction(session, result.tenant_id)
            session.execute(text("SELECT set_config('app.lead_purge', 'on', true)"))
            gone = (
                session.connection()
                .execute(
                    text(DELETE_EVENTS),
                    {"tenant_id": result.tenant_id, "batch": limit},
                )
                .rowcount
            )
            session.commit()
        total += gone
        result.examined += gone
        result.deleted += gone
        if gone < limit:
            break


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="anonymize old leads")
    parser.add_argument(
        "--apply", action="store_true", help="change data; without it only counts"
    )
    parser.add_argument("--batch", type=int, default=DEFAULT_BATCH)
    parser.add_argument("--max-per-tenant", type=int, default=DEFAULT_MAX_PER_TENANT)
    args = parser.parse_args(arguments)
    settings = MaintenanceSettings()  # pyright: ignore[reportCallIssue]
    password = settings.app_maintenance_password
    configure_logging("INFO", secrets=[password.get_secret_value()] if password else [])
    try:
        url = build_maintenance_database_url(settings)
    except ValueError as exc:
        print(f"lead retention failed: {exc}", file=sys.stderr)
        return 2
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        run = purge(
            engine,
            apply=args.apply,
            batch=args.batch,
            max_per_tenant=args.max_per_tenant,
        )
    except RetentionError as exc:
        print(f"lead retention failed: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    log_job(run, "lead retention done")
    mode = "changed" if run.apply else "expired (dry run, nothing changed)"
    count = (run.processed + run.deleted) if run.apply else run.examined
    print(
        f"lead retention {run.run_id}: {len(run.tenants)} tenants, {count} rows {mode}"
    )
    if run.failed:
        print(f"lead retention had {run.failed} failures", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
