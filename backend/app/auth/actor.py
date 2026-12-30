"""Authenticated request se brain ka `Actor` (kaun + uski tenant me permissions).

Pehchaan aur tenant `TenantAccess` se aate hain, jo bearer token + path ke tenant par
`require_permission` ne database se verify kiya hai. Permissions yahan har request par
usi tenant ke context me (RLS) dobara padhi jati hain: role/membership badalte hi agli
request me asar. Body, header ya LLM tool arguments se kuch nahi liya jata, aur koi
alag authorization system nahi: wahi memberships/roles/permissions tables.
"""

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth.authorization import TenantAccess
from app.brain.lifecycle import Actor
from app.database.tenant_context import set_tenant

# FIND_ACCESS jaisi hi shart (active user membership + active tenant), sab permissions.
LOAD_PERMISSIONS = (
    "SELECT DISTINCT p.code FROM memberships m "
    "JOIN tenants t ON t.id = m.tenant_id AND t.status = 'active' "
    "JOIN role_permissions rp ON rp.role_id = m.role_id "
    "JOIN permissions p ON p.id = rp.permission_id "
    "WHERE m.user_id = :user_id AND m.tenant_id = :tenant_id "
    "AND m.status = 'active'"
)


class ActorUnavailable(Exception):
    """Is tenant me user ka koi active haq nahi. API me 403 (wajah nahi batate)."""


def load_actor(session: Session, access: TenantAccess) -> Actor:
    if not isinstance(access, TenantAccess):
        raise ActorUnavailable("invalid access context")
    set_tenant(session, access.tenant_id)
    codes = (
        session.execute(
            text(LOAD_PERMISSIONS),
            {"user_id": access.user_id, "tenant_id": access.tenant_id},
        )
        .scalars()
        .all()
    )
    if not codes:
        raise ActorUnavailable("no active permissions in this tenant")
    return Actor(user_id=access.user_id, permissions=frozenset(codes))
