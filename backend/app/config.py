from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo root par rakhi .env file (backend/app/config.py se do level upar).
ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """App ki saari settings. Values environment variables ya .env se aati hain."""

    app_env: str = "development"
    log_level: str = "INFO"

    # Owner role: sirf migrations ke liye.
    postgres_db: str = "voice_sales_agent"
    postgres_user: str = "app_user"
    postgres_password: SecretStr
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # Runtime role: API ke roz ke queries. RLS isi par lagta hai.
    app_runtime_user: str = "app_runtime"
    app_runtime_password: SecretStr | None = None

    # Keycloak aane tak platform admin ka token. Na ho to admin endpoints band.
    platform_admin_token: SecretStr | None = None

    redis_host: str = "localhost"
    redis_port: int = 6379

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")
