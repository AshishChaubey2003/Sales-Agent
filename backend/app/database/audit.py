import json
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

INSERT_AUDIT_EVENT = (
    "INSERT INTO audit_events "
    "(tenant_id, actor_type, actor_user_id, action, resource_type, resource_id, "
    "outcome, request_id, detail) "
    "VALUES (:tenant_id, :actor_type, :actor_user_id, :action, :resource_type, "
    ":resource_id, :outcome, :request_id, CAST(:detail AS jsonb))"
)


def record_audit_event(
    session: Session,
    *,
    tenant_id: UUID,
    actor_type: str,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "success",
    actor_user_id: UUID | None = None,
    request_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Audit row likhta hai, caller ke hi transaction me. Commit caller karta hai.

    RLS ki wajah se isse pehle set_tenant(session, tenant_id) chalana zaroori hai.
    detail me password, token ya personal data kabhi mat daalo.
    """
    session.execute(
        text(INSERT_AUDIT_EVENT),
        {
            "tenant_id": tenant_id,
            "actor_type": actor_type,
            "actor_user_id": actor_user_id,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "outcome": outcome,
            "request_id": request_id,
            "detail": json.dumps(detail or {}, sort_keys=True),
        },
    )
