from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.health import router as health_router
from app.api.middleware import install_request_handling
from app.api.tenant_settings import router as tenant_settings_router
from app.api.tenants import router as tenants_router
from app.database.dependencies import get_settings
from app.logging_config import configure_logging


def _secret_values() -> list[str]:
    settings = get_settings()
    secrets = [
        settings.platform_admin_token,
        settings.app_runtime_password,
        settings.app_platform_password,
    ]
    return [s.get_secret_value() for s in secrets if s is not None]


configure_logging(get_settings().log_level, _secret_values())

app = FastAPI(title="Voice Sales Agent V2")
install_request_handling(app)
app.include_router(health_router)
app.include_router(auth_router)
app.include_router(tenants_router)
app.include_router(tenant_settings_router)
