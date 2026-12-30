"""Retention jobs ka saanjha hissa (R6): tenant loop, limits, result, audit record.

Har job (purge_conversations, purge_leads, purge_idempotency) isi ke upar bani hai.
Niyam:
- Har tenant apni transaction(s) me, `set_tenant` ke baad. Koi bina tenant ka DELETE
  nahi; RLS aur 0016 ke trigger doors asli roki hain, ye code unhe sirf chalata hai.
- Har transaction chhoti (lock_timeout 5s, statement_timeout 60s) aur bounded batch.
- Ek tenant fail ho to baaki chalte hain; error ka sirf type name likha jata hai
  (poore error text me SQL aur values ho sakti hain).
- Dry run (apply=False) kuch badalta nahi, sirf ginti.
- Logs aur audit detail me sirf ginti, ids aur timestamps. Personal data kabhi nahi.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.audit import record_audit_event
from app.database.tenant_context import set_tenant

logger = logging.getLogger("app.maintenance")

DEFAULT_BATCH = 1000
DEFAULT_MAX_PER_TENANT = 5000
# Policy maintenance_reads_tenants se saare tenants, deleted bhi (unka data bhi
# purana hota hai aur retention unpar bhi lagti hai).
LIST_TENANTS = "SELECT id FROM tenants ORDER BY id"
# Constants hain, values nahi; isliye SET LOCAL me seedhe likhe hain.
LIMITS = ("SET LOCAL lock_timeout = '5s'", "SET LOCAL statement_timeout = '60s'")


class RetentionError(Exception):
    """Job shuru hi nahi ho payi. Message me kabhi password ya data nahi hota."""


@dataclass
class TenantResult:
    tenant_id: UUID
    examined: int = 0  # candidate rows jo expired mili
    processed: int = 0  # anonymized / purged (rows jo "badli" gayi)
    deleted: int = 0  # child rows jo hati
    skipped: int = 0  # candidate jo ab chhodni padi (lock, ya activity aa gayi)
    failed: int = 0
    error: str | None = None


@dataclass
class JobResult:
    job: str
    run_id: str
    apply: bool
    tenants: list[TenantResult] = field(default_factory=list)
    stopped: bool = False  # graceful shutdown se beech me ruka

    def _total(self, name: str) -> int:
        return sum(getattr(t, name) for t in self.tenants)

    @property
    def examined(self) -> int:
        return self._total("examined")

    @property
    def processed(self) -> int:
        return self._total("processed")

    @property
    def deleted(self) -> int:
        return self._total("deleted")

    @property
    def skipped(self) -> int:
        return self._total("skipped")

    @property
    def failed(self) -> int:
        """Fail hui units + poora fail hue tenants."""
        return self._total("failed") + sum(
            1 for t in self.tenants if t.error is not None and t.failed == 0
        )

    @property
    def failed_tenants(self) -> list[TenantResult]:
        return [t for t in self.tenants if t.error is not None or t.failed]


@dataclass(frozen=True)
class Params:
    apply: bool
    batch: int
    max_per_tenant: int
    run_id: str
    should_stop: Callable[[], bool] = lambda: False


TenantFn = Callable[[Engine, TenantResult, Params], None]


def start_transaction(session: Session, tenant_id: UUID) -> None:
    """Limits lagao aur tenant set karo. Har retention transaction ki pehli cheez."""
    for limit in LIMITS:
        session.execute(text(limit))
    set_tenant(session, tenant_id)


def run_job(
    engine: Engine,
    job: str,
    fn: TenantFn,
    *,
    apply: bool,
    batch: int = DEFAULT_BATCH,
    max_per_tenant: int = DEFAULT_MAX_PER_TENANT,
    should_stop: Callable[[], bool] = lambda: False,
) -> JobResult:
    """Har tenant par `fn` chalata hai. Ek tenant ka fail baaki ko nahi rokta."""
    if batch < 1:
        raise RetentionError("batch must be at least 1")
    if max_per_tenant < 1:
        raise RetentionError("max_per_tenant must be at least 1")
    run = JobResult(job=job, run_id=uuid.uuid4().hex, apply=apply)
    params = Params(apply, batch, max_per_tenant, run.run_id, should_stop)
    try:
        with engine.connect() as conn:
            tenants = list(conn.execute(text(LIST_TENANTS)).scalars())
    except SQLAlchemyError as error:
        raise RetentionError(f"cannot list tenants: {type(error).__name__}") from None
    for tenant_id in tenants:
        if should_stop():
            run.stopped = True
            break
        result = TenantResult(tenant_id)
        run.tenants.append(result)
        try:
            fn(engine, result, params)
        except SQLAlchemyError as error:
            result.error = type(error).__name__
            logger.error(
                "retention job failed for tenant",
                extra={
                    "job": job,
                    "run_id": run.run_id,
                    "tenant_id": str(tenant_id),
                    "outcome": result.error,
                },
            )
    return run


def audit_unit(
    session: Session,
    tenant_id: UUID,
    params: Params,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    detail: dict[str, Any],
) -> None:
    """Audit row, usi transaction me jisme kaam hua: dono saath aate hain ya dono nahi.

    Isliye commit ke baad crash se "kaam hua, record nahi" nahi ho sakta, aur retry
    kisi purane kaam ka dobara record nahi likhta (wo kaam ab qualify hi nahi karta).
    detail me sirf ginti/cutoff; personal data kabhi nahi.
    """
    record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_type="system",
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        outcome="success",
        request_id=params.run_id,
        detail=detail,
    )


def record_failure(
    engine: Engine,
    result: TenantResult,
    params: Params,
    *,
    action: str,
    resource_type: str,
) -> None:
    """Failed units ka ek record (tenant per run), alag transaction me, sirf apply me.

    Ye record fail ho to job fail nahi hoti; sirf log me jata hai.
    """
    if not params.apply or not result.failed:
        return
    try:
        with Session(engine) as session:
            start_transaction(session, result.tenant_id)
            record_audit_event(
                session,
                tenant_id=result.tenant_id,
                actor_type="system",
                action=action,
                resource_type=resource_type,
                outcome="failure",
                request_id=params.run_id,
                detail={
                    "examined": result.examined,
                    "processed": result.processed,
                    "failed": result.failed,
                },
            )
            session.commit()
    except SQLAlchemyError as error:
        logger.error(
            "retention failure record not written: %s",
            type(error).__name__,
            extra={"run_id": params.run_id, "tenant_id": str(result.tenant_id)},
        )


def log_job(run: JobResult, message: str) -> None:
    logger.info(
        message,
        extra={
            "job": run.job,
            "run_id": run.run_id,
            "examined": run.examined,
            "processed": run.processed,
            "deleted": run.deleted,
            "skipped": run.skipped,
            "failed": run.failed,
        },
    )
