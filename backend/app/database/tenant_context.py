from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


def set_tenant(session: Session, tenant_id: UUID) -> None:
    """Is transaction ke liye tenant set karta hai.

    set_config(..., true) ka matlab: value sirf is transaction tak rehti hai.
    Commit ya rollback ke baad apne aap hat jati hai, to pooled connection par
    pichle request ka tenant kabhi nahi bachta.
    """
    session.execute(
        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )


def set_platform_admin(session: Session) -> None:
    """Is transaction me platform admin mode on karta hai (sirf admin endpoints)."""
    session.execute(text("SELECT set_config('app.platform_admin', 'on', true)"))
