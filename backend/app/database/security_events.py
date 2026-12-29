import logging
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.tenant_context import set_tenant
from app.request_context import get_request_id

logger = logging.getLogger("app.security")

# Token sahi hai par `users` me row nahi, to user_id NULL rehta hai.
INSERT_DENIAL = (
    "INSERT INTO security_events "
    "(user_id, target_tenant_id, permission, request_id) VALUES ("
    "(SELECT id FROM users WHERE issuer = :issuer AND subject = :subject), "
    ":tenant_id, :permission, :request_id)"
)


def record_denied_access(
    session: Session, *, issuer: str, subject: str, tenant_id: UUID, permission: str
) -> None:
    """Mana ki gayi (403) request ka pakka record, apni alag transaction me.

    Yahan database error bahar nahi jata: record na bane tab bhi caller ko 403
    hi dena hai. Token ya personal data yahan kabhi mat daalo.
    """
    try:
        session.rollback()  # denied request ka koi adhoora kaam save na ho
        set_tenant(session, tenant_id)  # RLS ka WITH CHECK
        session.execute(
            text(INSERT_DENIAL),
            {
                "issuer": issuer,
                "subject": subject,
                "tenant_id": tenant_id,
                "permission": permission,
                "request_id": get_request_id(),
            },
        )
        session.commit()
    except SQLAlchemyError as error:
        # Sirf error ka naam: poore text me SQL aur values hoti hain.
        logger.error("security event not saved: %s", type(error).__name__)
