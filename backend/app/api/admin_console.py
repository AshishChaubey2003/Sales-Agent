"""Admin console API (P8): leads, handoffs, usage numbers aur widget key.

Sab kuch tenant ke andar, Keycloak login + DB permission (`require_permission`), RLS
ke saath. Lead list me contact masked hai; poora contact sirf `leads.manage` ko, aur
har baar audit hota hai. Response me ciphertext, key id, blind index kabhi nahi.
"""

import re
import secrets
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.conversations import RuntimeDep
from app.api.public import normalize_origin
from app.auth.authorization import TenantAccess, require_permission
from app.brain import repository as repo
from app.crypto import decrypt
from app.database.audit import record_audit_event
from app.database.dependencies import get_session
from app.request_context import get_request_id

router = APIRouter(prefix="/tenants/{tenant_id}", tags=["admin console"])
SessionDep = Annotated[Session, Depends(get_session)]
NOT_FOUND = HTTPException(status_code=404, detail="Not found")


def _audit(
    session: Session,
    access: TenantAccess,
    action: str,
    resource_type: str,
    resource_id: str | None,
    detail: dict[str, object] | None = None,
) -> None:
    record_audit_event(
        session,
        tenant_id=access.tenant_id,
        actor_type="user",
        actor_user_id=access.user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=get_request_id(),
        detail=detail or {},
    )


# ---- masking ----------------------------------------------------------------------
def mask_name(value: str) -> str:
    return (value[:1] + "***") if value else ""


def mask_email(value: str) -> str:
    local, _, domain = value.partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


def mask_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    return f"*** {digits[-4:]}" if len(digits) >= 4 else "***"


# ---- leads ------------------------------------------------------------------------
class LeadSummary(BaseModel):
    id: UUID
    conversation_id: UUID
    status: str
    qualification_status: str
    created_at: datetime
    anonymized: bool
    name: str | None
    email: str | None
    phone: str | None


class LeadListOut(BaseModel):
    items: list[LeadSummary]
    limit: int
    offset: int


class LeadDetail(LeadSummary):
    pass


LEAD_COLUMNS = (
    "id, origin_conversation_id, status, qualification_status, created_at, "
    "anonymized_at, name_ciphertext, email_ciphertext, phone_ciphertext, key_id"
)
LIST_LEADS = (
    f"SELECT {LEAD_COLUMNS} FROM leads WHERE tenant_id = :t "  # nosec B608  # noqa: S608
    "ORDER BY created_at DESC, id DESC LIMIT :n OFFSET :o"
)
ONE_LEAD = f"SELECT {LEAD_COLUMNS} FROM leads WHERE tenant_id = :t AND id = :i"  # nosec B608  # noqa: S608


def _open(
    runtime_keys: Any, tenant_id: UUID, lead_id: UUID, row: Any
) -> tuple[str | None, str | None, str | None]:
    """Teen contact fields ko decrypt (AAD me column + lead id; encrypt_lead jaisa)."""
    values: list[str | None] = []
    for index, column in (
        (6, "name_ciphertext"),
        (7, "email_ciphertext"),
        (8, "phone_ciphertext"),
    ):
        blob = row[index]
        key_id = row[9]
        if blob is None or key_id is None:
            values.append(None)
            continue
        values.append(
            decrypt(
                runtime_keys,
                bytes(blob),
                key_id,
                tenant_id=tenant_id,
                table="leads",
                column=column,
                row_key=lead_id,
            ).decode()
        )
    return values[0], values[1], values[2]


def _summary(
    row: Any, plain: tuple[str | None, str | None, str | None], *, masked: bool
) -> dict[str, Any]:
    name, email, phone = plain
    return {
        "id": row[0],
        "conversation_id": row[1],
        "status": row[2],
        "qualification_status": row[3],
        "created_at": row[4],
        "anonymized": row[5] is not None,
        "name": (mask_name(name) if masked else name) if name else None,
        "email": (mask_email(email) if masked else email) if email else None,
        "phone": (mask_phone(phone) if masked else phone) if phone else None,
    }


@router.get("/leads")
def list_leads(
    access: Annotated[TenantAccess, Depends(require_permission("leads.read"))],
    session: SessionDep,
    runtime: RuntimeDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> LeadListOut:
    rows = session.execute(
        text(LIST_LEADS), {"t": access.tenant_id, "n": limit, "o": offset}
    ).all()
    session.rollback()
    items = [
        LeadSummary(
            **_summary(
                row, _open(runtime.keys, access.tenant_id, row[0], row), masked=True
            )
        )
        for row in rows
    ]
    return LeadListOut(items=items, limit=limit, offset=offset)


@router.get("/leads/{lead_id}")
def reveal_lead(
    lead_id: UUID,
    access: Annotated[TenantAccess, Depends(require_permission("leads.manage"))],
    session: SessionDep,
    runtime: RuntimeDep,
) -> LeadDetail:
    row = session.execute(text(ONE_LEAD), {"t": access.tenant_id, "i": lead_id}).first()
    if row is None:
        session.rollback()
        raise NOT_FOUND
    plain = _open(runtime.keys, access.tenant_id, lead_id, row)
    _audit(session, access, "lead.reveal", "lead", str(lead_id))
    session.commit()
    return LeadDetail(**_summary(row, plain, masked=False))


# ---- handoffs ---------------------------------------------------------------------
class HandoffOut(BaseModel):
    id: UUID
    conversation_id: UUID
    reason: str
    status: str
    created_at: datetime
    acknowledged_at: datetime | None
    resolved_at: datetime | None


class HandoffListOut(BaseModel):
    items: list[HandoffOut]
    limit: int
    offset: int


HANDOFF_COLUMNS = (
    "id, conversation_id, reason, status, created_at, acknowledged_at, resolved_at"
)
LIST_HANDOFFS = (
    f"SELECT {HANDOFF_COLUMNS} FROM handoff_events WHERE tenant_id = :t "  # nosec B608  # noqa: S608
    "AND (CAST(:s AS text) IS NULL OR status = CAST(:s AS text)) "
    "ORDER BY created_at DESC, id DESC LIMIT :n OFFSET :o"
)
ACK_HANDOFF = (
    "UPDATE handoff_events SET status = 'acknowledged', acknowledged_at = now(), "
    "acknowledged_by_user_id = :u, updated_at = now() "
    "WHERE tenant_id = :t AND id = :i AND status = 'open' "
    f"RETURNING {HANDOFF_COLUMNS}"  # nosec B608  # noqa: S608
)
RESOLVE_HANDOFF = (
    "UPDATE handoff_events SET status = 'resolved', resolved_at = now(), "
    "acknowledged_at = COALESCE(acknowledged_at, now()), "
    "acknowledged_by_user_id = COALESCE(acknowledged_by_user_id, :u), "
    "updated_at = now() WHERE tenant_id = :t AND id = :i "
    "AND status IN ('open', 'acknowledged') "
    f"RETURNING {HANDOFF_COLUMNS}"  # nosec B608  # noqa: S608
)
ReadAll = Annotated[TenantAccess, Depends(require_permission("conversations.read_all"))]


def _handoff(row: Any) -> HandoffOut:
    return HandoffOut(
        id=row[0],
        conversation_id=row[1],
        reason=row[2],
        status=row[3],
        created_at=row[4],
        acknowledged_at=row[5],
        resolved_at=row[6],
    )


@router.get("/handoffs")
def list_handoffs(
    access: ReadAll,
    session: SessionDep,
    status: Literal["open", "acknowledged", "resolved"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> HandoffListOut:
    rows = session.execute(
        text(LIST_HANDOFFS),
        {"t": access.tenant_id, "s": status, "n": limit, "o": offset},
    ).all()
    session.rollback()
    return HandoffListOut(items=[_handoff(r) for r in rows], limit=limit, offset=offset)


def _move(
    sql: str, action: str, handoff_id: UUID, access: TenantAccess, session: Session
) -> HandoffOut:
    row = session.execute(
        text(sql), {"t": access.tenant_id, "i": handoff_id, "u": access.user_id}
    ).first()
    if row is None:  # nahi mila, ya is state me nahi
        session.rollback()
        raise HTTPException(status_code=409, detail="Handoff cannot be moved")
    _audit(session, access, action, "handoff", str(handoff_id))
    session.commit()
    return _handoff(row)


@router.post("/handoffs/{handoff_id}/acknowledge")
def acknowledge_handoff(
    handoff_id: UUID, access: ReadAll, session: SessionDep
) -> HandoffOut:
    return _move(ACK_HANDOFF, "handoff.acknowledge", handoff_id, access, session)


@router.post("/handoffs/{handoff_id}/resolve")
def resolve_handoff(
    handoff_id: UUID, access: ReadAll, session: SessionDep
) -> HandoffOut:
    return _move(RESOLVE_HANDOFF, "handoff.resolve", handoff_id, access, session)


# ---- usage numbers ----------------------------------------------------------------
class StatsOut(BaseModel):
    conversations_total: int
    conversations_active: int
    conversations_handed_off: int
    conversations_last_7_days: int
    messages_total: int
    leads_total: int
    leads_last_7_days: int
    handoffs_open: int


STATS = (
    "SELECT "
    "(SELECT count(*) FROM conversations WHERE tenant_id = :t), "
    "(SELECT count(*) FROM conversations WHERE tenant_id = :t AND status = 'active'), "
    "(SELECT count(*) FROM conversations WHERE tenant_id = :t "
    "AND status = 'handed_off'), "
    "(SELECT count(*) FROM conversations WHERE tenant_id = :t "
    "AND started_at > now() - interval '7 days'), "
    "(SELECT COALESCE(sum(last_seq), 0) FROM conversations WHERE tenant_id = :t), "
    "(SELECT count(*) FROM leads WHERE tenant_id = :t), "
    "(SELECT count(*) FROM leads WHERE tenant_id = :t "
    "AND created_at > now() - interval '7 days'), "
    "(SELECT count(*) FROM handoff_events WHERE tenant_id = :t AND status = 'open')"
)


@router.get("/stats")
def stats(access: ReadAll, session: SessionDep) -> StatsOut:
    row = session.execute(text(STATS), {"t": access.tenant_id}).one()
    session.rollback()
    return StatsOut(
        conversations_total=row[0],
        conversations_active=row[1],
        conversations_handed_off=row[2],
        conversations_last_7_days=row[3],
        messages_total=int(row[4]),
        leads_total=row[5],
        leads_last_7_days=row[6],
        handoffs_open=row[7],
    )


# ---- widget key -------------------------------------------------------------------
class WidgetKeyOut(BaseModel):
    configured: bool
    public_key: str | None = None
    allowed_origins: list[str] = []
    enabled: bool = False


class WidgetKeyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rotate: bool = False
    allowed_origins: Annotated[list[str] | None, Field(max_length=20)] = None
    enabled: bool | None = None


def _key_out(row: repo.WidgetKeyRow | None) -> WidgetKeyOut:
    if row is None:
        return WidgetKeyOut(configured=False)
    return WidgetKeyOut(
        configured=True,
        public_key=row.public_key,
        allowed_origins=row.allowed_origins,
        enabled=row.enabled,
    )


@router.get("/widget")
def get_widget_key(
    access: Annotated[
        TenantAccess, Depends(require_permission("tenant_settings.read"))
    ],
    session: SessionDep,
) -> WidgetKeyOut:
    row = repo.fetch_widget_key(session, access.tenant_id)
    session.rollback()
    return _key_out(row)


@router.put("/widget")
def update_widget_key(
    body: WidgetKeyUpdate,
    access: Annotated[
        TenantAccess, Depends(require_permission("tenant_settings.update"))
    ],
    session: SessionDep,
) -> WidgetKeyOut:
    origins: list[str] | None = None
    if body.allowed_origins is not None:
        cleaned: list[str] = []
        for value in body.allowed_origins:
            normalized = normalize_origin(value)
            if normalized is None:
                raise HTTPException(status_code=422, detail="Invalid origin")
            if normalized not in cleaned:
                cleaned.append(normalized)
        origins = cleaned
    existing = repo.fetch_widget_key(session, access.tenant_id)
    new_key = secrets.token_urlsafe(32) if (body.rotate or existing is None) else None
    row = repo.upsert_widget_key(
        session,
        access.tenant_id,
        public_key=new_key,
        allowed_origins=origins,
        enabled=body.enabled,
    )
    _audit(
        session,
        access,
        "widget_key.update",
        "widget_key",
        None,
        {
            "rotated": new_key is not None,
            "origins": len(row.allowed_origins) if row else 0,
            "enabled": row.enabled if row else None,
        },
    )
    session.commit()
    return _key_out(row)
