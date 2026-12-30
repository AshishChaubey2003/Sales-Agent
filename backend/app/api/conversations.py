"""Internal Sales Brain conversation API (R5-E3): sirf logged-in staff/agent ke liye.

Public widget ya anonymous access nahi. Har request par: JWT -> user, path ke tenant me
membership + permission (DB, RLS), phir `load_actor` se uski poori permission set.
Identity/tenant/permissions body, header ya LLM args se kabhi nahi aate. Message ka text
log me nahi jata; response me sirf approved fields (koi key, ciphertext, blind index,
lead PII ya internal tool args nahi).
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth.actor import ActorUnavailable, load_actor
from app.auth.authorization import TenantAccess, require_permission
from app.auth.dependencies import require_user, user_identity
from app.auth.tokens import AuthenticatedUser
from app.brain import repository as repo
from app.brain.errors import BrainError, BrainNotConfigured
from app.brain.lifecycle import PERM_CHAT, PERM_READ, Actor
from app.brain.runtime import BrainRuntime
from app.cache.rate_limit import RateLimiter, get_rate_limiter, limit_or_continue
from app.config import Settings
from app.database.dependencies import get_session, get_settings

logger = logging.getLogger("app.api.conversations")

router = APIRouter(
    prefix="/tenants/{tenant_id}/conversations", tags=["sales brain conversations"]
)

MAX_CONTENT = 4000

# BrainError.code -> HTTP status. Message har code ka fixed hai (error ka apna text
# kabhi client ko nahi jata: usme conversation ke andar ki cheezein ho sakti hain).
STATUS_BY_CODE: dict[str, int] = {
    "not_found": 404,
    "forbidden": 403,
    "permission_denied": 403,
    "conversation_closed": 409,
    "turn_in_progress": 409,
    "idempotency_mismatch": 409,
    "superseded": 409,
    "duplicate_unresolved": 409,
    "invalid_transition": 409,
    "invalid_input": 422,
    "brain_not_configured": 503,
}
MESSAGE_BY_CODE: dict[str, str] = {
    "not_found": "Conversation not found",
    "forbidden": "Access denied",
    "permission_denied": "Access denied",
    "conversation_closed": "Conversation is closed",
    "turn_in_progress": "A turn is already running for this conversation",
    "idempotency_mismatch": "client_message_id was used with different content",
    "superseded": "This request was superseded by a newer attempt",
    "duplicate_unresolved": "An earlier attempt with this id is unresolved",
    "invalid_transition": "Conversation state does not allow this action",
    "invalid_input": "Invalid input",
    "brain_not_configured": "Sales brain is not configured",
}
DEFAULT_RETRY_SECONDS = 1


def http_error(error: BrainError) -> HTTPException:
    code = error.code if error.code in STATUS_BY_CODE else "invalid_input"
    headers: dict[str, str] | None = None
    if code == "turn_in_progress":
        retry = error.retry_after or DEFAULT_RETRY_SECONDS
        headers = {"Retry-After": str(max(1, int(retry)))}
    return HTTPException(
        status_code=STATUS_BY_CODE[code],
        detail={"code": code, "message": MESSAGE_BY_CODE[code]},
        headers=headers,
    )


@contextmanager
def brain_errors() -> Iterator[None]:
    try:
        yield
    except BrainError as error:
        raise http_error(error) from None


def get_runtime(request: Request) -> BrainRuntime:
    runtime: BrainRuntime | None = getattr(request.app.state, "brain_runtime", None)
    if runtime is None:
        raise http_error(BrainNotConfigured("not configured"))
    return runtime


RuntimeDep = Annotated[BrainRuntime, Depends(get_runtime)]
SessionDep = Annotated[Session, Depends(get_session)]
ChatAccess = Annotated[TenantAccess, Depends(require_permission(PERM_CHAT))]
ReadAccess = Annotated[TenantAccess, Depends(require_permission(PERM_READ))]


def resolve_actor(session: Session, access: TenantAccess) -> Actor:
    """Permissions DB se (tenant context me). Phir transaction chhodo: LLM call ke
    dauran request wala connection pool me wapas rehta hai."""
    try:
        actor = load_actor(session, access)
    except ActorUnavailable:
        raise HTTPException(status_code=403, detail="Access denied") from None
    finally:
        session.rollback()
    return actor


# ---- schemas ----------------------------------------------------------------------
class CreateConversationRequest(BaseModel):
    """Abhi koi field nahi: channel server tay karta hai (`internal`)."""

    model_config = ConfigDict(extra="forbid")


class SendMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_message_id: UUID
    content: Annotated[str, Field(min_length=1, max_length=MAX_CONTENT)]


class ConversationOut(BaseModel):
    id: UUID
    channel: str
    status: str
    stage: str
    message_count: int
    started_at: datetime
    last_activity_at: datetime
    ended_at: datetime | None
    created_by_me: bool


class ConversationListOut(BaseModel):
    items: list[ConversationOut]
    limit: int
    offset: int


class SendMessageOut(BaseModel):
    customer_seq: int
    assistant_seq: int
    reply: str
    stage: str
    replayed: bool


def to_out(row: repo.ConversationRow, actor: Actor) -> ConversationOut:
    return ConversationOut(
        id=row.id,
        channel=row.channel,
        status=row.status,
        stage=row.stage,
        message_count=row.last_seq,
        started_at=row.started_at,
        last_activity_at=row.last_activity_at,
        ended_at=row.ended_at,
        created_by_me=row.created_by_user_id == actor.user_id,
    )


# ---- endpoints --------------------------------------------------------------------
@router.post("", status_code=201)
def create_conversation(
    tenant_id: UUID,
    access: ChatAccess,
    session: SessionDep,
    runtime: RuntimeDep,
    body: CreateConversationRequest | None = None,
) -> ConversationOut:
    actor = resolve_actor(session, access)
    with brain_errors():
        row = runtime.conversations.create(access.tenant_id, actor)
    return to_out(row, actor)


@router.get("")
def list_conversations(
    tenant_id: UUID,
    access: ReadAccess,
    session: SessionDep,
    runtime: RuntimeDep,
    status: Literal["active", "closed", "handed_off"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> ConversationListOut:
    actor = resolve_actor(session, access)
    with brain_errors():
        rows = runtime.conversations.list_for(
            access.tenant_id, actor, status=status, limit=limit, offset=offset
        )
    return ConversationListOut(
        items=[to_out(row, actor) for row in rows], limit=limit, offset=offset
    )


@router.post("/{conversation_id}/close")
def close_conversation(
    tenant_id: UUID,
    conversation_id: UUID,
    access: ChatAccess,
    session: SessionDep,
    runtime: RuntimeDep,
) -> ConversationOut:
    actor = resolve_actor(session, access)
    with brain_errors():
        row = runtime.conversations.close(access.tenant_id, actor, conversation_id)
    return to_out(row, actor)


@router.post("/{conversation_id}/messages")
def send_message(
    tenant_id: UUID,
    conversation_id: UUID,
    body: SendMessageRequest,
    access: ChatAccess,
    session: SessionDep,
    runtime: RuntimeDep,
    user: Annotated[AuthenticatedUser, Depends(require_user)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> SendMessageOut:
    # LLM kharcha: user ki alag, kam hadd. Redis band ho to normal-user policy
    # (`limit_or_continue`): request chalne do, kyunki 120/min wali hadd ab bhi hai.
    limit_or_continue(
        limiter, "user-messages", user_identity(user), settings.rate_limit_user_messages
    )
    actor = resolve_actor(session, access)
    with brain_errors():
        outcome = runtime.turns.send_message(
            access.tenant_id,
            actor,
            conversation_id,
            body.client_message_id,
            body.content,
        )
    return SendMessageOut(
        customer_seq=outcome.customer_seq,
        assistant_seq=outcome.assistant_seq,
        reply=outcome.reply,
        stage=outcome.stage,
        replayed=outcome.replayed,
    )


class StaffMessage(BaseModel):
    seq: int
    role: str
    content: str | None
    intent: str | None
    stage: str | None


class ConversationDetailOut(BaseModel):
    conversation: ConversationOut
    messages: list[StaffMessage]
    redacted: bool


@router.get("/{conversation_id}")
def get_conversation_detail(
    conversation_id: UUID,
    access: ReadAccess,
    session: SessionDep,
    runtime: RuntimeDep,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> ConversationDetailOut:
    """Staff: `read_all` ko poora transcript (audit hota hai), baaki ko sirf apni
    conversation ka redacted view (`content` None)."""
    actor = resolve_actor(session, access)
    with brain_errors():
        view = runtime.conversations.get(
            access.tenant_id,
            actor,
            conversation_id,
            include_messages=True,
            before_seq=before_seq,
            limit=limit,
        )
    return ConversationDetailOut(
        conversation=to_out(view.conversation, actor),
        messages=[
            StaffMessage(
                seq=m.seq,
                role=m.role,
                content=m.content,
                intent=m.intent,
                stage=m.stage,
            )
            for m in view.messages
        ],
        redacted=view.redacted,
    )
