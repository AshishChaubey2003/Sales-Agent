from pydantic import SecretStr
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from app.config import BootstrapSettings, MaintenanceSettings, OwnerSettings, Settings


def build_database_url(settings: BootstrapSettings) -> URL:
    """Superuser ka URL. Sirf `db-bootstrap` (aur tests) ke liye, API nahi."""
    return URL.create(
        drivername="postgresql+psycopg",
        username=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )


def build_owner_database_url(settings: OwnerSettings) -> URL:
    """app_owner ka URL. 0012 ke baad ki migrations isse chalti hain."""
    password = settings.app_owner_password
    if password is None or not password.get_secret_value():
        raise ValueError("APP_OWNER_PASSWORD is not set")
    return URL.create(
        drivername="postgresql+psycopg",
        username="app_owner",
        password=password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )


def build_maintenance_database_url(settings: MaintenanceSettings) -> URL:
    """app_maintenance ka URL. Sirf audit purge isse chalta hai."""
    password = settings.app_maintenance_password
    if password is None or not password.get_secret_value():
        raise ValueError("APP_MAINTENANCE_PASSWORD is not set")
    return URL.create(
        drivername="postgresql+psycopg",
        username="app_maintenance",
        password=password.get_secret_value(),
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
    return _api_url(settings, settings.app_runtime_user, password)


def build_platform_database_url(settings: Settings) -> URL:
    """app_platform role ka URL. Sirf platform admin endpoints isse chalte hain."""
    password = settings.app_platform_password
    if password is None or not password.get_secret_value():
        raise ValueError("APP_PLATFORM_PASSWORD is not set")
    return _api_url(settings, settings.app_platform_user, password)


def _api_url(settings: Settings, user: str, password: SecretStr) -> URL:
    return URL.create(
        drivername="postgresql+psycopg",
        username=user,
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
