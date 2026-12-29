"""Redis me ginti: ek minute me kitni baar. Saare API workers ki ginti ek hi hai.

Minute pehli ginti se shuru hota hai (fixed window). Redis band ho to
LimiterUnavailable aata hai; kya karna hai ye bulane wala tay karta hai:
admin endpoints band (503), normal users chalte rehte hain.
"""

import hashlib
import ipaddress
import logging
import math
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Annotated, cast

from fastapi import Depends, HTTPException, Request
from redis import Redis
from redis.exceptions import RedisError

from app.cache.client import get_redis

logger = logging.getLogger("app.ratelimit")

WINDOW_MS = 60_000
# Redis band mile to itni der dobara nahi poochte, taaki har request na atke.
PAUSE_SECONDS = 2.0

# Poora script Redis me ek saath chalta hai, beech me koi aur ginti nahi ghusti.
# ARGV[1] = 1: gino. 0: sirf dekho. Bina expiry wali key ko expiry de dete hain,
# warna ginti kabhi khatam na hoti.
COUNT_SCRIPT = """
local count
if ARGV[1] == '1' then
    count = redis.call('INCR', KEYS[1])
else
    count = tonumber(redis.call('GET', KEYS[1]) or '0')
end
local ttl = redis.call('PTTL', KEYS[1])
if count > 0 and ttl < 0 then
    redis.call('PEXPIRE', KEYS[1], ARGV[2])
    ttl = tonumber(ARGV[2])
end
return {count, ttl}
"""


class LimiterUnavailable(Exception):
    """Redis se ginti nahi ho payi."""


class RateLimiter:
    def __init__(
        self,
        redis: Redis,
        window_ms: int = WINDOW_MS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._count = redis.register_script(COUNT_SCRIPT)
        self._window_ms = window_ms
        self._clock = clock
        self._paused_until = 0.0

    def hit(self, scope: str, identity: str, limit: int) -> int | None:
        """Ek ginta hai. Hadd paar ho to kitne second rukna hai, warna None."""
        count, ttl = self._run(scope, identity, "1")
        return _seconds(ttl) if count > limit else None

    def blocked(self, scope: str, identity: str, limit: int) -> int | None:
        """Bina gine dekhta hai: hadd poori ho chuki hai?"""
        count, ttl = self._run(scope, identity, "0")
        return _seconds(ttl) if count >= limit else None

    def _run(self, scope: str, identity: str, add: str) -> tuple[int, int]:
        if self._clock() < self._paused_until:
            raise LimiterUnavailable
        try:
            result = self._count(
                keys=[key_for(scope, identity)], args=[add, self._window_ms]
            )
        except (RedisError, OSError) as error:
            self._paused_until = self._clock() + PAUSE_SECONDS
            # Sirf error ka naam: poore text me host aur port hote hain.
            logger.error("rate limiting unavailable: %s", type(error).__name__)
            raise LimiterUnavailable from None
        count, ttl = cast(list[int], result)
        return count, ttl


def _seconds(ttl_ms: int) -> int:
    # Upar ki taraf: is waqt ke baad key pakka khatam ho chuki hogi.
    return max(1, math.ceil(ttl_ms / 1000))


def key_for(scope: str, identity: str) -> str:
    """IP ya user ID Redis me seedha nahi jata, sirf uska hash."""
    digest = hashlib.sha256(f"{scope}\0{identity}".encode()).hexdigest()
    return f"ratelimit:{scope}:{digest}"


def client_ip(request: Request) -> str:
    """Kis pate se request aayi. X-Forwarded-For yahan nahi padhte.

    Us header par bharosa Uvicorn ka FORWARDED_ALLOW_IPS tay karta hai: default me
    kisi par nahi. Ek IPv6 client ke paas aksar poora /64 hota hai, isliye uski
    ginti /64 par, warna har request naye pate se aa sakti hai.
    """
    host = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return "unknown"
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is None:
            return str(ipaddress.ip_network((address, 64), strict=False))
        address = address.ipv4_mapped
    return str(address)


def too_many_requests(retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail="Too many requests",
        headers={"Retry-After": str(retry_after)},
    )


@lru_cache
def _build_limiter(redis: Redis) -> RateLimiter:
    # Ek hi limiter, taaki "Redis band hai" wali yaad har request par na mite.
    return RateLimiter(redis)


def get_rate_limiter(redis: Annotated[Redis, Depends(get_redis)]) -> RateLimiter:
    return _build_limiter(redis)


def limit_or_continue(
    limiter: RateLimiter, scope: str, identity: str, limit: int
) -> None:
    """Normal users ke liye: hadd paar to 429, Redis band ho to chalne do."""
    try:
        retry_after = limiter.hit(scope, identity, limit)
    except LimiterUnavailable:
        return
    if retry_after is not None:
        logger.info("rate limit reached: %s", scope)
        raise too_many_requests(retry_after)
