import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException

from app.config import Settings
from app.database.dependencies import get_settings


def require_platform_admin(
    settings: Annotated[Settings, Depends(get_settings)],
    x_admin_token: Annotated[str | None, Header()] = None,
) -> None:
    """Platform admin ka token check karta hai. Keycloak aane tak ka raasta."""
    expected = settings.platform_admin_token
    if expected is None:
        # Token set hi nahi hai, to endpoint band rakho (fail closed).
        raise HTTPException(status_code=503, detail="Admin access is not configured")
    if x_admin_token is None or not secrets.compare_digest(
        x_admin_token, expected.get_secret_value()
    ):
        raise HTTPException(status_code=401, detail="Invalid admin token")
