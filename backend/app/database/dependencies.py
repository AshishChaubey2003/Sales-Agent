from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.session import (
    build_runtime_database_url,
    create_db_engine,
    create_session_factory,
)


@lru_cache
def get_settings() -> Settings:
    """Settings ek hi baar padhta hai, phir wahi object dobara deta hai."""
    return Settings()  # pyright: ignore[reportCallIssue]


@lru_cache
def get_engine() -> Engine:
    """Poori app ke liye ek hi engine. API hamesha app_runtime role se judti hai."""
    return create_db_engine(build_runtime_database_url(get_settings()))


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return create_session_factory(get_engine())


def get_session() -> Iterator[Session]:
    """Har request ko ek session deta hai, aur kaam ke baad use band kar deta hai."""
    with get_session_factory()() as session:
        yield session
