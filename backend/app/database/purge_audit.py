"""Purane audit_events hatana, app_maintenance ke saath (Compose me `audit-purge`).

Chalane ka tareeka: python -m app.database.purge_audit            (sirf ginti)
                    python -m app.database.purge_audit --apply    (asli delete)

Har tenant apni transaction me: tenant set, `app.audit_purge = on`, retention se
purani rows batches me DELETE, aur usi transaction me ek audit row jo batati hai
kitni gayi. Delete aur uska record saath aate hain ya dono nahi. Asli niyam
database ka trigger hai (migration 0014); ye script sirf use chalati hai.
"""

import argparse
import logging
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from sqlalchemy import Engine, create_engine, pool, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import MaintenanceSettings
from app.database.audit import record_audit_event
from app.database.session import build_maintenance_database_url
from app.database.tenant_context import set_tenant
from app.logging_config import configure_logging

logger = logging.getLogger("app.maintenance")

# Trigger me bhi yahi floor hai (0014). Setting isse neeche ho to 365 chalta hai.
RETENTION_FLOOR_DAYS = 365
DEFAULT_BATCH = 5000
PURGE_ACTION = "audit_events.purge"

# Policy maintenance_reads_tenants se saare tenants, deleted bhi (unki history
# bhi purani hoti hai). Jis tenant_id ki tenants me row nahi, wo yahan nahi aata.
LIST_TENANTS = "SELECT id FROM tenants ORDER BY id"
CUTOFF = (
    "SELECT greatest(retention_audit_days, :floor), "
    "now() - make_interval(days => greatest(retention_audit_days, :floor)) "
    "FROM tenant_settings WHERE tenant_id = :tenant_id"
)
COUNT_EXPIRED = "SELECT count(*) FROM audit_events WHERE created_at < :cutoff"
# id ke kram me chhote tukde: ek statement zyada der lock nahi rakhta.
DELETE_BATCH = (
    "DELETE FROM audit_events WHERE id IN (SELECT id FROM audit_events "
    "WHERE created_at < :cutoff ORDER BY id LIMIT :batch)"
)
# Constants hain, values nahi; isliye SET LOCAL me seedhe likhe hain.
LIMITS = ("SET LOCAL lock_timeout = '5s'", "SET LOCAL statement_timeout = '60s'")


class PurgeError(Exception):
    """Rukne ki wajah. Message me kabhi password nahi hota."""


@dataclass
class TenantResult:
    tenant_id: UUID
    expired: int = 0
    deleted: int = 0
    error: str | None = None


@dataclass
class RunResult:
    run_id: str
    apply: bool
    tenants: list[TenantResult] = field(default_factory=list)

    @property
    def failed(self) -> list[TenantResult]:
        return [t for t in self.tenants if t.error is not None]

    @property
    def deleted(self) -> int:
        return sum(t.deleted for t in self.tenants)


def purge(engine: Engine, *, apply: bool, batch: int = DEFAULT_BATCH) -> RunResult:
    """Har tenant ke liye expired rows ginta hai; apply ho to hatata hai."""
    if batch < 1:
        raise PurgeError("batch must be at least 1")
    run = RunResult(run_id=uuid.uuid4().hex, apply=apply)
    try:
        with engine.connect() as conn:
            tenants = list(conn.execute(text(LIST_TENANTS)).scalars())
    except SQLAlchemyError as error:
        raise PurgeError(f"cannot list tenants: {type(error).__name__}") from None
    for tenant_id in tenants:
        result = TenantResult(tenant_id)
        run.tenants.append(result)
        try:
            _purge_tenant(engine, result, run.run_id, apply, batch)
        except SQLAlchemyError as error:
            # Sirf error ka naam: poore text me SQL aur values hoti hain.
            result.error = type(error).__name__
            logger.error(
                "audit purge failed",
                extra={"run_id": run.run_id, "tenant_id": str(tenant_id)},
            )
            _record_failure(engine, result, run.run_id)
    return run


def _purge_tenant(
    engine: Engine, result: TenantResult, run_id: str, apply: bool, batch: int
) -> None:
    with Session(engine) as session:
        for limit in LIMITS:
            session.execute(text(limit))
        set_tenant(session, result.tenant_id)
        row = session.execute(
            text(CUTOFF),
            {"tenant_id": result.tenant_id, "floor": RETENTION_FLOOR_DAYS},
        ).one_or_none()
        if row is None:
            # 0013 ke baad har tenant ke paas settings hai; na ho to kuch mat chhuo.
            logger.warning(
                "tenant has no settings, skipped",
                extra={"run_id": run_id, "tenant_id": str(result.tenant_id)},
            )
            return
        retention_days, cutoff = int(row[0]), row[1]
        result.expired = int(
            session.execute(text(COUNT_EXPIRED), {"cutoff": cutoff}).scalar_one()
        )
        if not apply:
            session.rollback()
            _log(result, run_id, "audit purge dry run")
            return
        session.execute(text("SELECT set_config('app.audit_purge', 'on', true)"))
        while True:
            gone = (
                session.connection()
                .execute(text(DELETE_BATCH), {"cutoff": cutoff, "batch": batch})
                .rowcount
            )
            result.deleted += gone
            if gone < batch:
                break
        if result.deleted:
            _record(session, result, run_id, "success", cutoff, retention_days)
        session.commit()
        _log(result, run_id, "audit purge done")


def _record(
    session: Session,
    result: TenantResult,
    run_id: str,
    outcome: str,
    cutoff: datetime | None = None,
    retention_days: int | None = None,
) -> None:
    detail: dict[str, object] = {"deleted": result.deleted}
    if cutoff is not None:
        detail["cutoff"] = cutoff.isoformat()
        detail["retention_days"] = retention_days
    if result.error is not None:
        detail["error"] = result.error
    record_audit_event(
        session,
        tenant_id=result.tenant_id,
        actor_type="system",
        action=PURGE_ACTION,
        resource_type="audit_events",
        outcome=outcome,
        request_id=run_id,
        detail=detail,
    )


def _record_failure(engine: Engine, result: TenantResult, run_id: str) -> None:
    """Fail hone ka record, nayi transaction me. Ye bhi na bane to sirf log."""
    result.deleted = 0  # transaction wapas ho chuki, kuch nahi gaya
    try:
        with Session(engine) as session:
            set_tenant(session, result.tenant_id)
            _record(session, result, run_id, "failure")
            session.commit()
    except SQLAlchemyError as error:
        logger.error(
            "audit purge failure not recorded: %s",
            type(error).__name__,
            extra={"run_id": run_id, "tenant_id": str(result.tenant_id)},
        )


def _log(result: TenantResult, run_id: str, message: str) -> None:
    logger.info(
        "%s: %d expired",
        message,
        result.expired,
        extra={
            "run_id": run_id,
            "tenant_id": str(result.tenant_id),
            "deleted": result.deleted,
        },
    )


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="purge expired audit_events rows")
    parser.add_argument(
        "--apply", action="store_true", help="delete; without it only counts"
    )
    parser.add_argument("--batch", type=int, default=DEFAULT_BATCH)
    args = parser.parse_args(arguments)
    settings = MaintenanceSettings()  # pyright: ignore[reportCallIssue]
    password = settings.app_maintenance_password
    secrets = [password.get_secret_value()] if password else []
    configure_logging("INFO", secrets=secrets)
    try:
        url = build_maintenance_database_url(settings)
    except ValueError as exc:
        print(f"audit purge failed: {exc}", file=sys.stderr)
        return 2
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        run = purge(engine, apply=args.apply, batch=args.batch)
    except PurgeError as exc:
        print(f"audit purge failed: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    mode = "deleted" if run.apply else "expired (dry run, nothing deleted)"
    total = run.deleted if run.apply else sum(t.expired for t in run.tenants)
    print(f"audit purge {run.run_id}: {len(run.tenants)} tenants, {total} rows {mode}")
    if run.failed:
        print(f"audit purge failed for {len(run.failed)} tenants", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
