"""Keycloak access token ki jaanch: signature aur claims.

Yahan sirf "ye kaun hai" tay hota hai. Role, permission aur tenant ki jaanch
P2-6 me hai.
"""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Any
from urllib.request import urlopen

import jwt

logger = logging.getLogger("app.auth")

# Sirf yahi algorithm. Token ke header se algorithm kabhi nahi chunte.
ALGORITHMS = ["RS256"]
REQUIRED_CLAIMS = ["exp", "iss", "aud", "sub"]
CACHE_SECONDS = 300.0
# Anjaan `kid` wale token Keycloak par request ki baadh na la saken.
MIN_REFRESH_SECONDS = 30.0
FETCH_TIMEOUT_SECONDS = 5.0
LEEWAY_SECONDS = 10

FetchJwks = Callable[[str], dict[str, Any]]


class InvalidToken(Exception):
    """Token galat hai (client ki galti, 401)."""


class KeysUnavailable(Exception):
    """Signing keys nahi mil rahi (server ki dikkat, 503)."""


@dataclass(frozen=True)
class AuthenticatedUser:
    issuer: str
    subject: str


def fetch_jwks(url: str) -> dict[str, Any]:
    # URL config se aata hai (Settings), user input se nahi.
    with urlopen(url, timeout=FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
        return json.load(response)


class JwksCache:
    """Public keys ko `kid` se yaad rakhta hai.

    - Keys CACHE_SECONDS tak taazi maani jaati hain.
    - Naya `kid` dikhe to (key rotation) dobara laata hai, par
      MIN_REFRESH_SECONDS me ek se zyada baar nahi.
    - Keycloak band ho to pehle se mili keys chalti rehti hain.
    """

    def __init__(
        self,
        url: str,
        fetch: FetchJwks = fetch_jwks,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url
        self._fetch = fetch
        self._clock = clock
        self._lock = Lock()
        self._keys: dict[str, jwt.PyJWK] = {}
        self._loaded_at: float | None = None
        self._tried_at: float | None = None
        self._failed = False

    def get(self, kid: str) -> jwt.PyJWK:
        with self._lock:
            now = self._clock()
            stale = self._loaded_at is None or now - self._loaded_at >= CACHE_SECONDS
            may_try = (
                self._tried_at is None or now - self._tried_at >= MIN_REFRESH_SECONDS
            )
            if (stale or kid not in self._keys) and may_try:
                self._refresh(now)
            key = self._keys.get(kid)
            if key is not None:
                return key
            if self._failed:
                raise KeysUnavailable
            raise InvalidToken("unknown signing key")

    def _refresh(self, now: float) -> None:
        self._tried_at = now
        try:
            keys = {
                item["kid"]: jwt.PyJWK(item, algorithm="RS256")
                for item in self._fetch(self._url)["keys"]
                if item.get("kty") == "RSA" and item.get("use", "sig") == "sig"
            }
        except (OSError, ValueError, KeyError, TypeError, jwt.PyJWTError) as error:
            self._failed = True
            logger.warning("signing keys refresh failed: %s", type(error).__name__)
            return
        self._keys = keys
        self._loaded_at = now
        self._failed = False


class TokenVerifier:
    def __init__(self, issuer: str, audience: str, keys: JwksCache) -> None:
        self._issuer = issuer
        self._audience = audience
        self._keys = keys

    def verify(self, token: str) -> AuthenticatedUser:
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            # Algorithm pehle: galat algorithm par keys laane ki zaroorat nahi.
            if header.get("alg") not in ALGORITHMS or not isinstance(kid, str):
                raise InvalidToken("unsupported token header")
            claims = jwt.decode(
                token,
                key=self._keys.get(kid),
                algorithms=ALGORITHMS,
                issuer=self._issuer,
                audience=self._audience,
                leeway=LEEWAY_SECONDS,
                options={"require": REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as error:
            raise InvalidToken(type(error).__name__) from None
        # Keycloak access token me typ=Bearer hota hai; ID token me "ID".
        if claims.get("typ") != "Bearer" or not claims["sub"]:
            raise InvalidToken("not an access token")
        return AuthenticatedUser(issuer=claims["iss"], subject=claims["sub"])
