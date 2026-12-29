from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth.authorization import TenantAccess, require_permission
from app.database.dependencies import get_session

router = APIRouter(prefix="/tenants/{tenant_id}/settings", tags=["tenant settings"])

SELECT_SETTINGS = (
    "SELECT default_language, voice_recording_enabled, retention_messages_days, "
    "retention_widget_sessions_days, retention_ai_traces_days, "
    "retention_voice_events_days, retention_audit_days "
    "FROM tenant_settings WHERE tenant_id = :tenant_id"
)


class TenantSettingsOut(BaseModel):
    default_language: str
    voice_recording_enabled: bool
    retention_messages_days: int
    retention_widget_sessions_days: int
    retention_ai_traces_days: int
    retention_voice_events_days: int
    retention_audit_days: int


@router.get("")
def get_tenant_settings(
    access: Annotated[
        TenantAccess, Depends(require_permission("tenant_settings.read"))
    ],
    session: Annotated[Session, Depends(get_session)],
) -> TenantSettingsOut:
    row = (
        session.execute(text(SELECT_SETTINGS), {"tenant_id": access.tenant_id})
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Tenant settings not found")
    return TenantSettingsOut(**row)
