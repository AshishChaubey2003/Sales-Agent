import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request

from app.cache.rate_limit import (
    LimiterUnavailable,
    RateLimiter,
    client_ip,
    get_rate_limiter,
    too_many_requests,
)
from app.config import Settings
from app.database.dependencies import get_settings

# Isse chhota token "configured nahi" maana jata hai. Khaali string ("") bhi.
# Compose "${PLATFORM_ADMIN_TOKEN:-}" missing value ko "" bana deta hai, aur
# compare_digest("", "") True deta hai, isliye length check zaroori hai.
MIN_TOKEN_LENGTH = 32


def require_platform_admin(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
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
    valid = x_admin_token is not None and secrets.compare_digest(
        x_admin_token.encode("utf-8"), expected.get_secret_value().encode("utf-8")
    )
    # Hadd poori hone par sahi token bhi rukta hai. Warna hadd ke baad bhi token
    # aazmate rehte, aur sahi milte hi pata chal jata.
    check = limiter.blocked if valid else limiter.hit
    try:
        retry_after = check(
            "admin-failures", client_ip(request), settings.rate_limit_admin_failures
        )
    except LimiterUnavailable:
        # Ginti ke bina token aazmane ki koi hadd nahi, isliye band (fail closed).
        raise HTTPException(
            status_code=503, detail="Admin access is not available"
        ) from None
    if retry_after is not None:
        raise too_many_requests(retry_after)
    if not valid:
        raise HTTPException(status_code=401, detail="Invalid admin token")
