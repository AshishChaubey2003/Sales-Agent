"""Visitor token: HMAC-SHA256 se sign kiya hua chhota token (nayi library nahi).

Isme sirf: version, tenant id, visitor id, issued-at, expiry. Koi permission, role ya
secret nahi. Permissions server tay karta hai (sirf chat + lead capture), isliye token
churane se bhi staff ka haq nahi milta. Secret sirf server par hai.
"""

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from uuid import UUID

VERSION = 1
MAX_TOKEN_BYTES = 1024


class InvalidVisitorToken(Exception):
    """Token kharab, badla hua, expire ya galat version. Wajah client ko nahi jati."""


@dataclass(frozen=True)
class Visitor:
    tenant_id: UUID
    visitor_id: UUID
    expires_at: int


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: bytes, body: str) -> str:
    return _b64(hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest())


def issue(
    secret: bytes,
    tenant_id: UUID,
    visitor_id: UUID,
    ttl_seconds: int,
    now: float | None = None,
) -> tuple[str, int]:
    issued = int(now if now is not None else time.time())
    expires = issued + ttl_seconds
    payload = {
        "v": VERSION,
        "t": str(tenant_id),
        "u": str(visitor_id),
        "i": issued,
        "e": expires,
    }
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    return f"{body}.{_sign(secret, body)}", expires


def verify(secret: bytes, token: str, now: float | None = None) -> Visitor:
    if not token or len(token) > MAX_TOKEN_BYTES or token.count(".") != 1:
        raise InvalidVisitorToken("malformed")
    body, signature = token.split(".")
    try:
        expected = _sign(secret, body)
    except UnicodeEncodeError:
        raise InvalidVisitorToken("malformed") from None
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise InvalidVisitorToken("bad signature")
    try:
        payload = json.loads(_unb64(body))
        if payload["v"] != VERSION:
            raise InvalidVisitorToken("version")
        visitor = Visitor(
            tenant_id=UUID(payload["t"]),
            visitor_id=UUID(payload["u"]),
            expires_at=int(payload["e"]),
        )
    except InvalidVisitorToken:
        raise
    except (ValueError, KeyError, TypeError):
        raise InvalidVisitorToken("malformed") from None
    if visitor.expires_at <= int(now if now is not None else time.time()):
        raise InvalidVisitorToken("expired")
    return visitor
