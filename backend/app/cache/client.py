from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.config import Settings
from app.database.dependencies import get_settings

# Redis ek hi network me hai; itni der me jawab na aaye to use band maano.
TIMEOUT_SECONDS = 0.25


@lru_cache
def build_redis(host: str, port: int) -> Redis:
    """Ek process me ek hi client (andar connection pool). Abhi connect nahi karta."""
    return Redis(
        host=host,
        port=port,
        socket_connect_timeout=TIMEOUT_SECONDS,
        socket_timeout=TIMEOUT_SECONDS,
        # Library ki apni dobara-koshish band: har request ko rokna mehenga hai.
        retry=Retry(NoBackoff(), 0),
    )


def get_redis(settings: Annotated[Settings, Depends(get_settings)]) -> Redis:
    return build_redis(settings.redis_host, settings.redis_port)
