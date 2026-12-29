"""FastAPI dependency: `require_user` se endpoint par login zaroori ho jata hai."""

import logging
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.tokens import (
    AuthenticatedUser,
    InvalidToken,
    JwksCache,
    KeysUnavailable,
    TokenVerifier,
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


def require_user(
    verifier: Annotated[TokenVerifier | None, Depends(get_token_verifier)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AuthenticatedUser:
    if verifier is None:
        # Keycloak set hi nahi hai, to band rakho (fail closed).
        raise HTTPException(status_code=503, detail="Authentication is not configured")
    if credentials is None:
        raise _unauthorized("Not authenticated")
    try:
        return verifier.verify(credentials.credentials)
    except KeysUnavailable:
        raise HTTPException(
            status_code=503, detail="Authentication is not available"
        ) from None
    except InvalidToken as error:
        # Sirf wajah ka naam log hota hai, token kabhi nahi.
        logger.info("token rejected: %s", error)
        raise _unauthorized("Invalid token") from None
