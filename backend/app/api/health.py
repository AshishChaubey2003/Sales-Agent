import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.cache.client import get_redis
from app.config import Settings
from app.crypto.keys import KeyFileError, load_key_provider
from app.database.dependencies import get_session, get_settings

logger = logging.getLogger(__name__)

SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    """App zinda hai ya nahi. Database ko nahi chhoota."""
    return {"status": "healthy"}


@router.get("/health/db")
def health_db(response: Response, session: SessionDep) -> dict[str, str]:
    """Database tak pahunch kar SELECT 1 chalata hai."""
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        # Detail sirf log me, response me nahi (usme host/user ho sakta hai).
        logger.exception("database health check failed")
        response.status_code = 503
        return {"status": "unhealthy", "database": "down"}
    return {"status": "healthy", "database": "up"}


@router.get("/health/redis")
def health_redis(
    response: Response, redis: Annotated[Redis, Depends(get_redis)]
) -> dict[str, str]:
    """Redis ko PING karta hai."""
    try:
        redis.ping()
    except (RedisError, OSError) as error:
        # Sirf error ka naam: poore text me host aur port hote hain.
        logger.error("redis health check failed: %s", type(error).__name__)
        response.status_code = 503
        return {"status": "unhealthy", "redis": "down"}
    return {"status": "healthy", "redis": "up"}


@router.get("/health/keys")
def health_keys(response: Response, settings: SettingsDep) -> dict[str, object]:
    """Encryption key file ki haalat. Key material, path ya file ki tafseel nahi.

    - File set hi nahi: configured false, 200 (P2/P3 mode; brain 503 dega, R5).
    - File set par kharab/gayab: configured false, 503 (galat config).
    - File theek: configured true, current data key id aur key ginti.
    """
    if settings.data_keys_file is None:
        return {"status": "unconfigured", "configured": False}
    try:
        provider = load_key_provider(settings.data_keys_file)
    except KeyFileError as error:
        # Sirf error ka message (usme path ya material nahi hota).
        logger.error("key file health check failed: %s", error)
        response.status_code = 503
        return {"status": "misconfigured", "configured": False}
    return {
        "status": "healthy",
        "configured": True,
        "current_data_key_id": provider.data_current,
        "data_key_count": len(provider.data_key_ids()),
        "index_key_count": len(provider.index_key_ids()),
    }
