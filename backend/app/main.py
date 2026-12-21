from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.tenants import router as tenants_router

app = FastAPI(title="Voice Sales Agent V2")
app.include_router(health_router)
app.include_router(tenants_router)
