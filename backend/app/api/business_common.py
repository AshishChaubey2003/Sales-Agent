"""Business endpoints ke saanjhe tukde: kya badla, audit, aur constraint se 409.

Har write usi transaction me apna audit row likhta hai (`write_audit` ke baad
caller commit karta hai), isliye kaam hua aur record nahi, aisa kabhi nahi hota.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.authorization import TenantAccess, require_permission
from app.database.audit import record_audit_event
from app.database.dependencies import get_session
from app.database.errors import violated_constraint
from app.request_context import get_request_id

SessionDep = Annotated[Session, Depends(get_session)]
ReadAccess = Annotated[TenantAccess, Depends(require_permission("business.read"))]
CatalogAccess = Annotated[TenantAccess, Depends(require_permission("catalog.manage"))]
HoursAccess = Annotated[
    TenantAccess, Depends(require_permission("business_hours.manage"))
]
ProfileAccess = Annotated[
    TenantAccess, Depends(require_permission("business_profile.manage"))
]


def changes_of(
    before: dict[str, Any], sent: dict[str, Any | None], *, partial: bool = True
) -> dict[str, dict[str, Any]]:
    """Kaunse field asli me badal rahe hain: {field: {"from": x, "to": y}}.

    partial (PATCH): None ka matlab "ye field bheja hi nahi".
    """
    return {
        name: {"from": _plain(before[name]), "to": _plain(value)}
        for name, value in sent.items()
        if name in before and not (partial and value is None) and value != before[name]
    }


def _plain(value: Any) -> Any:
    """JSON me jaane layak: date, time, UUID aur Decimal ko text bana dete hain."""
    if value is None or isinstance(value, bool | int | str):
        return value
    return str(value)


def write_audit(
    session: Session,
    access: TenantAccess,
    *,
    action: str,
    resource_type: str,
    resource_id: UUID | str,
    detail: dict[str, Any],
) -> None:
    record_audit_event(
        session,
        tenant_id=access.tenant_id,
        actor_type="user",
        actor_user_id=access.user_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        request_id=get_request_id(),
        detail=detail,
    )


def conflict(
    error: IntegrityError, mapping: dict[str, tuple[int, str]]
) -> HTTPException:
    """Jaana pehchana constraint hi 409/422 banta hai; baaki error upar jata hai."""
    name = violated_constraint(error)
    if name not in mapping:
        raise error
    status, message = mapping[name]
    return HTTPException(status_code=status, detail=message)
