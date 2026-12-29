from typing import Annotated, Self

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.authorization import TenantAccess, require_permission
from app.database.audit import record_audit_event
from app.database.dependencies import get_session
from app.database.errors import violated_constraint
from app.request_context import get_request_id

router = APIRouter(prefix="/tenants/{tenant_id}/settings", tags=["tenant settings"])

SELECT_SETTINGS = (
    "SELECT default_language, voice_recording_enabled, retention_messages_days, "
    "retention_widget_sessions_days, retention_ai_traces_days, "
    "retention_voice_events_days, retention_audit_days "
    "FROM tenant_settings WHERE tenant_id = :tenant_id"
)
LOCK_SETTINGS = SELECT_SETTINGS + " FOR UPDATE"
# NULL = ye field nahi bheja, purani value rahe. Column ke naam yahan pakke likhe
# hain, client ke bheje naam se SQL kabhi nahi banta.
UPDATE_SETTINGS = (
    "UPDATE tenant_settings SET "
    "default_language = coalesce(:default_language, default_language), "
    "retention_messages_days = "
    "coalesce(:retention_messages_days, retention_messages_days), "
    "retention_widget_sessions_days = "
    "coalesce(:retention_widget_sessions_days, retention_widget_sessions_days), "
    "retention_ai_traces_days = "
    "coalesce(:retention_ai_traces_days, retention_ai_traces_days), "
    "retention_voice_events_days = "
    "coalesce(:retention_voice_events_days, retention_voice_events_days), "
    "updated_at = now() WHERE tenant_id = :tenant_id"
)
VOICE_ERROR = "retention_voice_events_days must not exceed retention_messages_days"


class TenantSettingsOut(BaseModel):
    default_language: str
    voice_recording_enabled: bool
    retention_messages_days: int
    retention_widget_sessions_days: int
    retention_ai_traces_days: int
    retention_voice_events_days: int
    retention_audit_days: int


Days = Annotated[int, Field(ge=1, le=3650)]


class TenantSettingsUpdate(BaseModel):
    """Jo field bheja wahi badlega. Anjaan ya band field par 422.

    retention_audit_days aur voice_recording_enabled yahan nahi hain, aur
    app_runtime ko unhe badalne ka database haq bhi nahi hai.
    """

    model_config = ConfigDict(extra="forbid")

    default_language: Annotated[
        str | None, Field(pattern=r"^[a-z]{2,3}(-[A-Z]{2})?$")
    ] = None
    retention_messages_days: Days | None = None
    retention_widget_sessions_days: Days | None = None
    retention_ai_traces_days: Days | None = None
    retention_voice_events_days: Days | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> Self:
        if all(value is None for value in self.model_dump().values()):
            raise ValueError("send at least one setting")
        return self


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


@router.patch("")
def update_tenant_settings(
    body: TenantSettingsUpdate,
    access: Annotated[
        TenantAccess, Depends(require_permission("tenant_settings.update"))
    ],
    session: Annotated[Session, Depends(get_session)],
) -> TenantSettingsOut:
    tenant = {"tenant_id": access.tenant_id}
    row = session.execute(text(LOCK_SETTINGS), tenant).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Tenant settings not found")
    sent = body.model_dump()
    changes = {
        name: {"from": row[name], "to": value}
        for name, value in sent.items()
        if value is not None and value != row[name]
    }
    updated = {**row, **{name: change["to"] for name, change in changes.items()}}
    if changes:
        try:
            session.execute(text(UPDATE_SETTINGS), {**sent, **tenant})
        except IntegrityError as error:
            session.rollback()
            if violated_constraint(error) != "tenant_settings_voice_days_check":
                raise
            raise HTTPException(status_code=422, detail=VOICE_ERROR) from None
        record_audit_event(
            session,
            tenant_id=access.tenant_id,
            actor_type="user",
            actor_user_id=access.user_id,
            action="tenant_settings.update",
            resource_type="tenant_settings",
            resource_id=str(access.tenant_id),
            request_id=get_request_id(),
            detail=changes,
        )
        session.commit()
    return TenantSettingsOut(**updated)
