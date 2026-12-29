import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.cache.client import get_redis
from app.database.dependencies import get_session

logger = logging.getLogger(__name__)

SessionDep = Annotated[Session, Depends(get_session)]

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
