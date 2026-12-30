from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.admin_console import router as admin_console_router
from app.api.auth import router as auth_router
from app.api.business_hours import router as business_hours_router
from app.api.business_profile import router as business_profile_router
from app.api.catalog import router as catalog_router
from app.api.conversations import router as conversations_router
from app.api.health import router as health_router
from app.api.middleware import install_request_handling
from app.api.prices import product_prices_router, service_prices_router
from app.api.products import router as products_router
from app.api.public import PublicCorsMiddleware
from app.api.public import router as public_router
from app.api.services import router as services_router
from app.api.tenant_settings import router as tenant_settings_router
from app.api.tenants import router as tenants_router
from app.brain.runtime import start_runtime
from app.database.dependencies import get_session_factory, get_settings
from app.logging_config import configure_logging


def _secret_values() -> list[str]:
    settings = get_settings()
    secrets = [
        settings.platform_admin_token,
        settings.app_runtime_password,
        settings.app_platform_password,
        settings.groq_api_key,
    ]
    values = [s.get_secret_value() for s in secrets if s is not None]
    # Key file ka path bhi logs se hata do (us jagah ka pata bhi na chale).
    if settings.data_keys_file is not None:
        values.append(str(settings.data_keys_file))
    return values


configure_logging(get_settings().log_level, _secret_values())


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Brain runtime startup par banta hai (import par nahi); shutdown par band."""
    app.state.brain_runtime = start_runtime(get_settings(), get_session_factory)
    try:
        yield
    finally:
        runtime = app.state.brain_runtime
        app.state.brain_runtime = None
        if runtime is not None:
            runtime.close()


app = FastAPI(title="Voice Sales Agent V2", lifespan=lifespan)
app.add_middleware(PublicCorsMiddleware)
install_request_handling(app)
app.include_router(health_router)
app.include_router(auth_router)
app.include_router(tenants_router)
app.include_router(tenant_settings_router)
app.include_router(business_profile_router)
app.include_router(business_hours_router)
app.include_router(catalog_router)
app.include_router(conversations_router)
app.include_router(public_router)
app.include_router(admin_console_router)
# Price routers products/services ke apne routers se pehle: "/{id}/prices" aur
# "/{id}/price" pehle match hon, "/{id}" baad me.
app.include_router(product_prices_router)
app.include_router(products_router)
app.include_router(service_prices_router)
app.include_router(services_router)
