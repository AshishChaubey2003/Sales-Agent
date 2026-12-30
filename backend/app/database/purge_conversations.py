"""Purani conversations ka content hatana (R6), app_maintenance ke saath.

Chalane ka tareeka: python -m app.database.purge_conversations           (sirf ginti)
                    python -m app.database.purge_conversations --apply   (asli purge)

Policy (approved design): har tenant ka cutoff = now() - tenant_settings.
retention_messages_days (default 180). Conversation tab qualify karti hai jab
`status <> 'purged' AND last_activity_at < cutoff` (strictly purani). Aise me
messages, conversation_summaries aur handoff_events hat jate hain aur conversation
ek `purged` stub ban jati hai (leads aur consent usse jude hain, isliye row rehti hai).

Ek conversation = ek transaction: conversation row `FOR UPDATE SKIP LOCKED` se
lock, cutoff dobara check, child rows delete, stub update aur audit row.

Turn se bachav: turn ka lease koi pakda hua lock nahi, ek committed column hai
(`claim_lease`). Par wahi UPDATE `last_activity_at = now()` bhi likhta hai, aur purge
ka cutoff kam se kam 1 din purana hai (retention CHECK > 0 din, lease 120 s), isliye
lease wali conversation candidate hi nahi banti. Candidate chunne ke baad turn aa
jaye to row lock ke neeche cutoff dobara check hota hai (skip). Purge row lock pakde
ho aur turn aaye to `claim_lease` ka UPDATE ruk kar `status = 'active'` dobara dekhta
hai aur 0 rows paata hai (409). app_maintenance turn_lease_* padh nahi sakta.
Beech me crash ho to transaction wapas, conversation phir qualify karegi: idempotent.
Asli rok database ka trigger door hai (0016); ye script use sirf kholti hai.
"""

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import MaintenanceSettings
from app.database.retention import (
    DEFAULT_BATCH,
    DEFAULT_MAX_PER_TENANT,
    JobResult,
    Params,
    RetentionError,
    TenantResult,
    audit_unit,
    log_job,
    record_failure,
    run_job,
    start_transaction,
)
from app.database.session import build_maintenance_database_url
from app.logging_config import configure_logging

logger = logging.getLogger("app.maintenance")

JOB = "conversations"
AUDIT_ACTION = "conversations.purge"

CUTOFF = (
    "SELECT retention_messages_days, "
    "now() - make_interval(days => retention_messages_days) "
    "FROM tenant_settings WHERE tenant_id = :tenant_id"
)
# conversations_activity_idx (tenant_id, last_activity_at) se range scan.
CANDIDATES = (
    "SELECT id FROM conversations WHERE tenant_id = :tenant_id "
    "AND status <> 'purged' AND last_activity_at < :cutoff "
    "ORDER BY last_activity_at, id LIMIT :limit"
)
COUNT_CANDIDATES = (
    "SELECT count(*) FROM conversations WHERE tenant_id = :tenant_id "
    "AND status <> 'purged' AND last_activity_at < :cutoff"
)
LOCK_ONE = (
    "SELECT status FROM conversations WHERE tenant_id = :tenant_id AND id = :id "
    "AND status <> 'purged' AND last_activity_at < :cutoff FOR UPDATE SKIP LOCKED"
)
# Child rows: chhote tukde, id ke kram me. Door trigger har row par cutoff dobara
# check karta hai (fail closed).
CHILD_TABLES = ("handoff_events", "conversation_summaries", "messages")
DELETE_CHILD = (
    "DELETE FROM {table} WHERE id IN (SELECT id FROM {table} "
    "WHERE tenant_id = :tenant_id AND conversation_id = :id ORDER BY id LIMIT :batch)"
)
# ended_at nahi chhute: app_maintenance use padh nahi sakta; purani value rehti hai.
MARK_PURGED = (
    "UPDATE conversations SET status = 'purged', purged_at = now(), "
    "turn_lease_id = NULL, turn_lease_until = NULL, updated_at = now() "
    "WHERE tenant_id = :tenant_id AND id = :id"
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
    with Session(engine) as session:
        start_transaction(session, result.tenant_id)
        row = session.execute(
            text(CUTOFF), {"tenant_id": result.tenant_id}
        ).one_or_none()
        if row is None:
            # 0013 ke baad har tenant ke paas settings hai; na ho to kuch mat chhuo.
            logger.warning(
                "tenant has no settings, skipped",
                extra={"job": JOB, "tenant_id": str(result.tenant_id)},
            )
            return
        retention_days, cutoff = int(row[0]), row[1]
        if not params.apply:
            result.examined = int(
                session.execute(
                    text(COUNT_CANDIDATES),
                    {"tenant_id": result.tenant_id, "cutoff": cutoff},
                ).scalar_one()
            )
            session.rollback()
            return
        ids = list(
            session.execute(
                text(CANDIDATES),
                {
                    "tenant_id": result.tenant_id,
                    "cutoff": cutoff,
                    "limit": params.max_per_tenant,
                },
            ).scalars()
        )
        session.rollback()
    result.examined = len(ids)
    for conversation_id in ids:
        if params.should_stop():
            break
        try:
            outcome = _purge_one(
                engine,
                result.tenant_id,
                conversation_id,
                cutoff,
                params,
                retention_days,
            )
        except SQLAlchemyError as error:
            result.failed += 1
            logger.error(
                "conversation purge failed",
                extra={
                    "job": JOB,
                    "run_id": params.run_id,
                    "tenant_id": str(result.tenant_id),
                    "outcome": type(error).__name__,
                },
            )
            continue
        if outcome is None:
            result.skipped += 1
        else:
            result.processed += 1
            result.deleted += outcome
    record_failure(
        engine, result, params, action=AUDIT_ACTION, resource_type="conversations"
    )


def _purge_one(
    engine: Engine,
    tenant_id: UUID,
    conversation_id: UUID,
    cutoff: datetime,
    params: Params,
    retention_days: int,
) -> int | None:
    """Ek conversation purge karta hai. Child rows ki ginti, ya None agar chhodi.

    Delete, stub update aur audit row ek hi transaction me: teeno saath ya koi nahi.
    """
    ids = {"tenant_id": tenant_id, "id": conversation_id}
    with Session(engine) as session:
        start_transaction(session, tenant_id)
        locked = session.execute(
            text(LOCK_ONE), {**ids, "cutoff": cutoff}
        ).scalar_one_or_none()
        if locked is None:
            # Turn chal raha hai (row locked), ya activity aa gayi, ya kisi aur ne
            # purge kar di. Kuch mat badlo.
            session.rollback()
            return None
        # Door: sirf is transaction me, sirf is cutoff ke liye (fail closed).
        session.execute(text("SELECT set_config('app.conversation_purge', 'on', true)"))
        session.execute(
            text("SELECT set_config('app.conversation_purge_cutoff', :c, true)"),
            {"c": cutoff.isoformat()},
        )
        removed = 0
        per_table: dict[str, int] = {}
        for table in CHILD_TABLES:
            per_table[table] = 0
            while True:
                gone = (
                    session.connection()
                    .execute(
                        text(DELETE_CHILD.format(table=table)),
                        {**ids, "batch": params.batch},
                    )
                    .rowcount
                )
                removed += gone
                per_table[table] += gone
                if gone < params.batch:
                    break
        session.execute(text(MARK_PURGED), ids)
        audit_unit(
            session,
            tenant_id,
            params,
            action=AUDIT_ACTION,
            resource_type="conversations",
            resource_id=str(conversation_id),
            detail={
                "cutoff": cutoff.isoformat(),
                "retention_days": retention_days,
                "previous_status": locked,
                "deleted": per_table,
            },
        )
        session.commit()
        return removed


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="purge old conversation content")
    parser.add_argument(
        "--apply", action="store_true", help="purge; without it only counts"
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
        print(f"conversation purge failed: {exc}", file=sys.stderr)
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
        print(f"conversation purge failed: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    log_job(run, "conversation purge done")
    mode = "purged" if run.apply else "expired (dry run, nothing changed)"
    count = run.processed if run.apply else run.examined
    print(
        f"conversation purge {run.run_id}: {len(run.tenants)} tenants, "
        f"{count} conversations {mode}"
    )
    if run.failed:
        print(f"conversation purge had {run.failed} failures", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
