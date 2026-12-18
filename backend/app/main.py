from fastapi import FastAPI

from app.api.health import router as health_router

app = FastAPI(title="Voice Sales Agent V2")
app.include_router(health_router)
