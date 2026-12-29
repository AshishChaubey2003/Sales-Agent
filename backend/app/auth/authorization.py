"""User is tenant me ye kaam kar sakta hai ya nahi.

Tenant ID client bhejta hai, isliye wo sirf ek request hai. Haq database ki
membership, role aur permission se hi milta hai, aur har request par dobara
padha jata hai: membership suspend hote hi access band ho jata hai.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth.dependencies import require_user, user_identity
from app.auth.tokens import AuthenticatedUser
from app.cache.rate_limit import RateLimiter, get_rate_limiter, limit_or_continue
from app.config import Settings
from app.database.dependencies import get_session, get_settings
from app.database.security_events import record_denied_access
from app.database.tenant_context import set_tenant

logger = logging.getLogger("app.auth")

# Ek bhi cheez na mile (user, tenant, membership, role, permission) to koi row nahi.
FIND_ACCESS = (
    "SELECT u.id FROM users u "
    "JOIN memberships m ON m.user_id = u.id AND m.status = 'active' "
    "JOIN tenants t ON t.id = m.tenant_id AND t.status = 'active' "
    "JOIN role_permissions rp ON rp.role_id = m.role_id "
    "JOIN permissions p ON p.id = rp.permission_id "
    "WHERE u.issuer = :issuer AND u.subject = :subject "
    "AND m.tenant_id = :tenant_id AND p.code = :permission"
)


@dataclass(frozen=True)
class TenantAccess:
    tenant_id: UUID
    user_id: UUID


def require_permission(permission: str) -> Callable[..., TenantAccess]:
    """Endpoint ke path me `tenant_id` hona chahiye.

    Pass hone par session usi tenant ke context me rehta hai, isliye endpoint
    wahi `get_session` session use kare. Commit ke baad context hat jata hai.
    """

    def check(
        tenant_id: UUID,
        user: Annotated[AuthenticatedUser, Depends(require_user)],
        session: Annotated[Session, Depends(get_session)],
        settings: Annotated[Settings, Depends(get_settings)],
        limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    ) -> TenantAccess:
        set_tenant(session, tenant_id)
        user_id = session.execute(
            text(FIND_ACCESS),
            {
                "issuer": user.issuer,
                "subject": user.subject,
                "tenant_id": tenant_id,
                "permission": permission,
            },
        ).scalar_one_or_none()
        if user_id is None:
            # Sab wajah ka ek hi jawab: tenant hai ya nahi, ye pata na chale.
            logger.info("access denied: %s", permission)
            # Hadd ke baad 429: us request ka record nahi banta, isliye ek user
            # security_events ko bhar nahi sakta.
            limit_or_continue(
                limiter,
                "user-denials",
                user_identity(user),
                settings.rate_limit_user_denials,
            )
            record_denied_access(
                session,
                issuer=user.issuer,
                subject=user.subject,
                tenant_id=tenant_id,
                permission=permission,
            )
            raise HTTPException(status_code=403, detail="Access denied")
        return TenantAccess(tenant_id=tenant_id, user_id=user_id)

    return check
