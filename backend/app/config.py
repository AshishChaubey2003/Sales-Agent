from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo root par rakhi .env file (backend/app/config.py se do level upar).
ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """App ki saari settings. Values environment variables ya .env se aati hain."""

    app_env: str = "development"
    log_level: str = "INFO"

    # Database ka thikana. Owner ka user/password yahan NAHI hai (BootstrapSettings).
    postgres_db: str = "voice_sales_agent"
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # Runtime role: API ke roz ke queries. RLS isi par lagta hai.
    app_runtime_user: str = "app_runtime"
    app_runtime_password: SecretStr | None = None

    # Platform role: sirf admin endpoints (tenant banana, dhoondhna). Password na
    # ho to wahi endpoints 503 dete hain, baaki API chalti rehti hai.
    app_platform_user: str = "app_platform"
    app_platform_password: SecretStr | None = None

    # Keycloak aane tak platform admin ka token. Na ho to admin endpoints band.
    platform_admin_token: SecretStr | None = None

    # Keycloak token ki jaanch. Issuer wahi jo token me likha hota hai; JWKS URL
    # wahan ka jahan se API keys la sakti hai (Docker me alag host). Khaali ho to
    # login wale endpoints 503 dete hain.
    keycloak_issuer: str | None = None
    keycloak_jwks_url: str | None = None
    keycloak_audience: str = "sales-agent-api"

    redis_host: str = "localhost"
    redis_port: int = 6379

    # P4 field encryption ki key file (repo ke bahar). Na ho to brain/lead/
    # conversation endpoints 503 "not_configured" denge (R5 me wire hoga);
    # P2/P3 bina iske chalte rehte hain. Key material yahan kabhi nahi.
    data_keys_file: Path | None = None

    # Har minute ki hadd. Pehli do IP address par, baaki do user par.
    # 0 se hadd "band" nahi hoti: galti se suraksha hatne ke bajay API ruk jaye.
    rate_limit_admin_failures: int = Field(default=5, ge=1)
    rate_limit_login_failures: int = Field(default=30, ge=1)
    rate_limit_user_requests: int = Field(default=120, ge=1)
    rate_limit_user_denials: int = Field(default=20, ge=1)

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")

    @field_validator("keycloak_jwks_url")
    @classmethod
    def _http_jwks_url(cls, value: str | None) -> str | None:
        # urlopen `file://` bhi khol leta hai, isliye sirf http/https.
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("KEYCLOAK_JWKS_URL must be an http or https URL")
        return value

    @field_validator("log_level")
    @classmethod
    def _valid_log_level(cls, value: str) -> str:
        level = value.upper()
        if level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ValueError(
                "LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL"
            )
        return level


class BootstrapSettings(BaseSettings):
    """Shuruaati setup (`db-bootstrap`) ki settings. Superuser sirf yahan hai.

    API process ise use nahi karta. Compose me ye credentials sirf `db-bootstrap`
    service ko milte hain, `migrate` aur `api` ko nahi.
    """

    postgres_db: str = "voice_sales_agent"
    postgres_user: str = "app_user"
    postgres_password: SecretStr
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # Runtime role ka naya password. Owner password se alag secret hona chahiye.
    app_runtime_user: str = "app_runtime"
    app_runtime_password: SecretStr | None = None

    # Platform role ka password. Khaali ho to us role ka login band rehta hai.
    app_platform_user: str = "app_platform"
    app_platform_password: SecretStr | None = None

    # app_owner ka password: tables ka owner, 0012 ke baad ki migrations.
    app_owner_password: SecretStr | None = None

    # app_maintenance ka password (audit purge). Khaali ho to us role ka login band.
    app_maintenance_password: SecretStr | None = None

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")


class MaintenanceSettings(BaseSettings):
    """Audit purge (`audit-purge`) ki settings. Sirf app_maintenance ka password."""

    postgres_db: str = "voice_sales_agent"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    app_maintenance_password: SecretStr | None = None

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")


class OwnerSettings(BaseSettings):
    """Roz ki migrations (`migrate`) ki settings. Superuser password yahan nahi."""

    postgres_db: str = "voice_sales_agent"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    app_owner_password: SecretStr | None = None

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")
