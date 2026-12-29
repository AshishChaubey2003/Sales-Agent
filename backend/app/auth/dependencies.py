"""FastAPI dependency: `require_user` se endpoint par login zaroori ho jata hai."""

import logging
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.tokens import (
    AuthenticatedUser,
    InvalidToken,
    JwksCache,
    KeysUnavailable,
    TokenVerifier,
)
from app.cache.rate_limit import (
    RateLimiter,
    client_ip,
    get_rate_limiter,
    limit_or_continue,
)
from app.config import Settings
from app.database.dependencies import get_settings

logger = logging.getLogger("app.auth")
bearer = HTTPBearer(auto_error=False)


@lru_cache
def _build_verifier(issuer: str, jwks_url: str, audience: str) -> TokenVerifier:
    # Cache isliye ki keys ki cache har request par nayi na bane.
    return TokenVerifier(issuer, audience, JwksCache(jwks_url))


def get_token_verifier(
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenVerifier | None:
    if not (
        settings.keycloak_issuer
        and settings.keycloak_jwks_url
        and settings.keycloak_audience
    ):
        return None
    return _build_verifier(
        settings.keycloak_issuer,
        settings.keycloak_jwks_url,
        settings.keycloak_audience,
    )


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"}
    )


def user_identity(user: AuthenticatedUser) -> str:
    return f"{user.issuer}\0{user.subject}"


def require_user(
    request: Request,
    verifier: Annotated[TokenVerifier | None, Depends(get_token_verifier)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> AuthenticatedUser:
    if verifier is None:
        # Keycloak set hi nahi hai, to band rakho (fail closed).
        raise HTTPException(status_code=503, detail="Authentication is not configured")

    def reject(detail: str) -> HTTPException:
        # Sahi token wale isse nahi rukte: ek IP ke peeche poora office ho sakta hai.
        limit_or_continue(
            limiter,
            "login-failures",
            client_ip(request),
            settings.rate_limit_login_failures,
        )
        return _unauthorized(detail)

    if credentials is None:
        raise reject("Not authenticated")
    try:
        user = verifier.verify(credentials.credentials)
    except KeysUnavailable:
        raise HTTPException(
            status_code=503, detail="Authentication is not available"
        ) from None
    except InvalidToken as error:
        # Sirf wajah ka naam log hota hai, token kabhi nahi.
        logger.info("token rejected: %s", error)
        raise reject("Invalid token") from None
    limit_or_continue(
        limiter,
        "user-requests",
        user_identity(user),
        settings.rate_limit_user_requests,
    )
    return user
