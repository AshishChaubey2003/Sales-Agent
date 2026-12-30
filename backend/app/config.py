from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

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

    # Sales Brain ka LLM (R5-B). `fake` sirf tests ke liye; production me mana hai.
    # GROQ_MODEL owner deta hai: koi default nahi (S-11). Key ya model na ho to
    # brain endpoints 503 "not_configured" denge; baaki API chalti rehti hai.
    llm_provider: Literal["groq", "fake"] = "groq"
    groq_api_key: SecretStr | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str | None = None
    llm_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    llm_max_retries: int = Field(default=2, ge=0, le=5)

    # Har minute ki hadd. Pehli do IP address par, baaki do user par.
    # 0 se hadd "band" nahi hoti: galti se suraksha hatne ke bajay API ruk jaye.
    rate_limit_admin_failures: int = Field(default=5, ge=1)
    rate_limit_login_failures: int = Field(default=30, ge=1)
    rate_limit_user_requests: int = Field(default=120, ge=1)
    rate_limit_user_denials: int = Field(default=20, ge=1)
    # Brain message (LLM kharcha) par user ki alag, kam hadd; baaki endpoints par
    # `rate_limit_user_requests` pehle se lagti hai.
    rate_limit_user_messages: int = Field(default=30, ge=1)
    # Public widget (anonymous visitors): har minute, IP par aur visitor par.
    rate_limit_visitor_sessions: int = Field(default=20, ge=1)
    rate_limit_visitor_requests: int = Field(default=60, ge=1)
    rate_limit_visitor_tenant_messages: int = Field(default=300, ge=1)

    # Website widget ka visitor token. Secret sirf server par; browser ko kabhi nahi.
    # Na ho to public widget endpoints band (503), baaki app chalta rahe.
    visitor_token_secret: SecretStr | None = None
    visitor_token_ttl_seconds: int = Field(default=1800, ge=60, le=86400)

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")

    @field_validator("visitor_token_secret", mode="before")
    @classmethod
    def _visitor_secret(cls, value: object) -> object:
        if isinstance(value, str):
            if not value.strip():
                return None
            if len(value) < 32:
                raise ValueError("VISITOR_TOKEN_SECRET must be at least 32 characters")
        return value

    @field_validator("keycloak_jwks_url")
    @classmethod
    def _http_jwks_url(cls, value: str | None) -> str | None:
        # urlopen `file://` bhi khol leta hai, isliye sirf http/https.
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("KEYCLOAK_JWKS_URL must be an http or https URL")
        return value

    @field_validator("groq_api_key", mode="before")
    @classmethod
    def _blank_key_is_missing(cls, value: object) -> object:
        # `GROQ_API_KEY=` (khaali) ka matlab "set nahi", galat key nahi.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("groq_model")
    @classmethod
    def _blank_model_is_missing(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return value.strip()

    @field_validator("groq_base_url")
    @classmethod
    def _groq_url_allow_list(cls, value: str) -> str:
        # Key sirf Groq ke https host par jaye; koi aur host nahi (key leak se bachav).
        parsed = urlparse(value)
        if parsed.scheme != "https" or parsed.hostname != "api.groq.com":
            raise ValueError("GROQ_BASE_URL must be an https://api.groq.com URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("GROQ_BASE_URL must not contain credentials or a query")
        return value.rstrip("/")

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
    # Retention worker (python -m app.database.maintenance_worker). Sab bounded.
    maintenance_interval_seconds: int = Field(default=3600, ge=60, le=86400)
    maintenance_batch_size: int = Field(default=1000, ge=1, le=10000)
    maintenance_max_per_tenant: int = Field(default=5000, ge=1, le=1000000)
    # Audit purge pehle manual tha (owner decision); scheduler me opt-in, default off.
    maintenance_audit_purge_enabled: bool = False
    maintenance_status_file: str = "/tmp/maintenance-status.json"  # noqa: S108  # nosec B108

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")


class OwnerSettings(BaseSettings):
    """Roz ki migrations (`migrate`) ki settings. Superuser password yahan nahi."""

    postgres_db: str = "voice_sales_agent"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    app_owner_password: SecretStr | None = None

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")
