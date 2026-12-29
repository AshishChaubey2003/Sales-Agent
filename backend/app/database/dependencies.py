import logging
from collections.abc import Iterator
from functools import lru_cache

from fastapi import HTTPException
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.session import (
    build_platform_database_url,
    build_runtime_database_url,
    create_db_engine,
    create_session_factory,
)

logger = logging.getLogger("app.database")


@lru_cache
def get_settings() -> Settings:
    """Settings ek hi baar padhta hai, phir wahi object dobara deta hai."""
    return Settings()  # pyright: ignore[reportCallIssue]


@lru_cache
def get_engine() -> Engine:
    """app_runtime role ka engine. Platform admin ke alawa sab isi se chalta hai."""
    return create_db_engine(build_runtime_database_url(get_settings()))


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return create_session_factory(get_engine())


def get_session() -> Iterator[Session]:
    """Har request ko ek session deta hai, aur kaam ke baad use band kar deta hai."""
    with get_session_factory()() as session:
        yield session


@lru_cache
def get_platform_session_factory() -> sessionmaker[Session]:
    engine = create_db_engine(build_platform_database_url(get_settings()))
    return create_session_factory(engine)


def get_platform_session() -> Iterator[Session]:
    """app_platform role ka session. Sirf platform admin endpoints ke liye."""
    with get_platform_session_factory()() as session:
        try:
            session.connection()
        except OperationalError:
            # Galat password ya database band. Error ka text log nahi karte.
            logger.warning("platform database login failed")
            raise HTTPException(
                status_code=503, detail="Admin access is not available"
            ) from None
        yield session
