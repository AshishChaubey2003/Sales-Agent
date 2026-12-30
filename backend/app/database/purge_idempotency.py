"""Expired idempotency_keys hatana (R6), app_maintenance ke saath.

Chalane ka tareeka: python -m app.database.purge_idempotency            (sirf ginti)
                    python -m app.database.purge_idempotency --apply    (asli delete)

Policy: key 24 ghante (app ka TTL) baad `expires_at` par expire hoti hai; sirf
`expires_at < now()` wali rows hatti hain. Asli rok trigger ka door hai (0016, sirf
app_maintenance aur sirf expired). Jab tak expiry nahi aayi, row (aur uska
retry/lease) rehti hai, isliye kisi pending kaam ka record nahi katta. Batch id ke
kram me; do worker ek row par ladein to doosre ka DELETE bas 0 row hata hai.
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
    audit_unit,
    log_job,
    run_job,
    start_transaction,
)
from app.database.session import build_maintenance_database_url
from app.logging_config import configure_logging

logger = logging.getLogger("app.maintenance")

JOB = "idempotency"
AUDIT_ACTION = "idempotency_keys.purge"
COUNT_EXPIRED = (
    "SELECT count(*) FROM idempotency_keys "
    "WHERE tenant_id = :tenant_id AND expires_at < now()"
)
# idempotency_keys_expiry_idx (tenant_id, expires_at) se range scan.
DELETE_BATCH = (
    "DELETE FROM idempotency_keys WHERE id IN (SELECT id FROM idempotency_keys "
    "WHERE tenant_id = :tenant_id AND expires_at < now() "
    "ORDER BY expires_at, id LIMIT :batch)"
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
    ids = {"tenant_id": result.tenant_id}
    if not params.apply:
        with Session(engine) as session:
            start_transaction(session, result.tenant_id)
            result.examined = int(
                session.execute(text(COUNT_EXPIRED), ids).scalar_one()
            )
            session.rollback()
        return
    total = 0
    while total < params.max_per_tenant and not params.should_stop():
        limit = min(params.batch, params.max_per_tenant - total)
        with Session(engine) as session:
            start_transaction(session, result.tenant_id)
            gone = (
                session.connection()
                .execute(text(DELETE_BATCH), {**ids, "batch": limit})
                .rowcount
            )
            if gone:
                audit_unit(
                    session,
                    result.tenant_id,
                    params,
                    action=AUDIT_ACTION,
                    resource_type="idempotency_keys",
                    detail={"count": gone},
                )
            session.commit()
        total += gone
        result.examined += gone
        result.deleted += gone
        if gone < limit:
            break


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="purge expired idempotency keys")
    parser.add_argument(
        "--apply", action="store_true", help="delete; without it only counts"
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
        print(f"idempotency purge failed: {exc}", file=sys.stderr)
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
        print(f"idempotency purge failed: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    log_job(run, "idempotency purge done")
    mode = "deleted" if run.apply else "expired (dry run, nothing deleted)"
    count = run.deleted if run.apply else run.examined
    print(
        f"idempotency purge {run.run_id}: {len(run.tenants)} tenants, "
        f"{count} keys {mode}"
    )
    if run.failed:
        print(f"idempotency purge had {run.failed} failures", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
