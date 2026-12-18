import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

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
