from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings


def build_database_url(settings: Settings) -> URL:
    """Settings se Postgres ka connection URL banata hai."""
    return URL.create(
        drivername="postgresql+psycopg",
        username=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )


def create_db_engine(settings: Settings) -> Engine:
    """Engine banata hai. Yahan database se connect NAHI hota, sirf taiyari hoti hai."""
    return create_engine(build_database_url(settings), pool_pre_ping=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Aisi factory deta hai jo naye database sessions banati hai."""
    return sessionmaker(bind=engine, expire_on_commit=False)
