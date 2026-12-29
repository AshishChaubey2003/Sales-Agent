import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException

from app.config import Settings
from app.database.dependencies import get_settings

# Isse chhota token "configured nahi" maana jata hai. Khaali string ("") bhi.
# Compose "${PLATFORM_ADMIN_TOKEN:-}" missing value ko "" bana deta hai, aur
# compare_digest("", "") True deta hai, isliye length check zaroori hai.
MIN_TOKEN_LENGTH = 32


def require_platform_admin(
    settings: Annotated[Settings, Depends(get_settings)],
    x_admin_token: Annotated[str | None, Header()] = None,
) -> None:
    """Platform admin ka token check karta hai. Keycloak aane tak ka raasta."""
    expected = settings.platform_admin_token
    database = settings.app_platform_password
    if (
        expected is None
        or len(expected.get_secret_value()) < MIN_TOKEN_LENGTH
        or database is None
        or not database.get_secret_value()
    ):
        # Token ya platform password set nahi hai, to endpoint band (fail closed).
        raise HTTPException(status_code=503, detail="Admin access is not configured")
    # Bytes se compare: header me non-ASCII ho to compare_digest(str) TypeError
    # deta hai aur 500 ban jata hai. Bytes me galat token sirf 401 deta hai.
    if x_admin_token is None or not secrets.compare_digest(
        x_admin_token.encode("utf-8"), expected.get_secret_value().encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="Invalid admin token")
