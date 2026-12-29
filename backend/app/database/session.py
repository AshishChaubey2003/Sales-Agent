from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from app.config import MigrationSettings, Settings


def build_database_url(settings: MigrationSettings) -> URL:
    """Owner role ka URL. Sirf migrations isse chalti hain, API nahi."""
    return URL.create(
        drivername="postgresql+psycopg",
        username=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )


def build_runtime_database_url(settings: Settings) -> URL:
    """app_runtime role ka URL. API isse chalti hai, aur RLS isi par lagta hai."""
    password = settings.app_runtime_password
    if password is None:
        # Owner password par wapas nahi jaate, warna RLS chupchap bypass ho jata.
        raise ValueError("APP_RUNTIME_PASSWORD is not set")
    return URL.create(
        drivername="postgresql+psycopg",
        username=settings.app_runtime_user,
        password=password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )


def create_db_engine(url: URL) -> Engine:
    """Engine banata hai. Yahan database se connect NAHI hota, sirf taiyari hoti hai."""
    return create_engine(url, pool_pre_ping=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Aisi factory deta hai jo naye database sessions banati hai."""
    return sessionmaker(bind=engine, expire_on_commit=False)
