"""Public website-widget API (P8): anonymous visitors, tenant-scoped, chat only.

Visitor ko sirf: session lena, apni conversation banana/padhna/band karna, message
bhejna, insaan se baat manga. Koi staff permission nahi: token me permissions hoti hi
nahi, server `sales_brain.chat` + `leads.capture` hi deta hai. Tenant token se aata
hai (kabhi body/URL se nahi), aur har request par widget key (enabled + origin) DB se
dobara dekhi jati hai. Public key secret nahi hai; asli rok origin allow-list, token ki
chhoti umar, rate limit aur server-side permission set hai.

CORS: token Authorization header me hai (cookie nahi), isliye origin ko echo karna
safe hai: bina valid token ke kuch padha nahi ja sakta, aur token sirf allow-listed
origin se milta hai.
"""

import hmac
import logging
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.conversations import (
    MAX_CONTENT,
    RuntimeDep,
    SendMessageOut,
    brain_errors,
)
from app.brain import repository as repo
from app.brain.consent_flow import PERM_CAPTURE
from app.brain.lifecycle import PERM_CHAT, Actor
from app.cache.rate_limit import (
    RateLimiter,
    client_ip,
    get_rate_limiter,
    limit_or_continue,
)
from app.config import Settings
from app.database.dependencies import get_session, get_settings
from app.database.tenant_context import set_tenant
from app.visitor import tokens

logger = logging.getLogger("app.api.public")

PREFIX = "/public/v1"
bearer = HTTPBearer(auto_error=False)
DENIED = HTTPException(status_code=403, detail="Access denied")
SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
LimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
router = APIRouter(prefix=PREFIX, tags=["public widget"])


# ---- CORS (sirf /public/v1) -------------------------------------------------------
class PublicCorsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(PREFIX):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is None:
            await self.app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS" and "access-control-request-method" in headers:
            response = Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                    "Access-Control-Max-Age": "600",
                    "Vary": "Origin",
                },
            )
            await response(scope, receive, send)
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                out["Access-Control-Allow-Origin"] = origin
                out["Access-Control-Expose-Headers"] = "Retry-After, X-Request-ID"
                out["Vary"] = "Origin"
                out["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_cors)


def normalize_origin(value: str) -> str | None:
    """`https://shop.example.com` jaisa hi origin; path/query/credentials nahi."""
    parts = urlsplit(value.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    if parts.path not in {"", "/"} or parts.query or parts.fragment or parts.username:
        return None
    host = parts.hostname.lower()
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


def origin_allowed(origin: str | None, allowed: list[str]) -> bool:
    if origin is None:
        return False
    normalized = normalize_origin(origin)
    return normalized is not None and normalized in allowed


# ---- auth -------------------------------------------------------------------------
def visitor_secret(settings: Settings) -> bytes:
    if settings.visitor_token_secret is None:
        raise HTTPException(status_code=503, detail="Public widget is not configured")
    return settings.visitor_token_secret.get_secret_value().encode()


@dataclass(frozen=True)
class VisitorAccess:
    tenant_id: UUID
    actor: Actor


def require_visitor(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> VisitorAccess:
    secret = visitor_secret(settings)
    if credentials is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        visitor = tokens.verify(secret, credentials.credentials)
    except tokens.InvalidVisitorToken:
        raise HTTPException(status_code=401, detail="Not authenticated") from None
    limit_or_continue(
        limiter,
        "visitor-requests",
        str(visitor.visitor_id),
        settings.rate_limit_visitor_requests,
    )
    try:
        set_tenant(session, visitor.tenant_id)
        key = repo.fetch_widget_key(session, visitor.tenant_id)
    finally:
        session.rollback()
    if key is None or not key.enabled:
        raise DENIED
    origin = request.headers.get("origin")
    if origin is not None and not origin_allowed(origin, key.allowed_origins):
        raise DENIED
    actor = Actor(
        user_id=visitor.visitor_id, permissions=frozenset({PERM_CHAT, PERM_CAPTURE})
    )
    return VisitorAccess(tenant_id=visitor.tenant_id, actor=actor)


VisitorDep = Annotated[VisitorAccess, Depends(require_visitor)]


# ---- schemas ----------------------------------------------------------------------
class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    public_key: Annotated[str, Field(min_length=32, max_length=128)]


class SessionOut(BaseModel):
    token: str
    expires_in: int


class PublicMessage(BaseModel):
    seq: int
    role: str
    content: str


class PublicConversationOut(BaseModel):
    id: UUID
    status: str
    stage: str
    message_count: int
    messages: list[PublicMessage] = []


class PublicSendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_message_id: UUID
    content: Annotated[str, Field(min_length=1, max_length=MAX_CONTENT)]


def to_public(
    row: repo.ConversationRow, messages: list[PublicMessage] | None = None
) -> PublicConversationOut:
    return PublicConversationOut(
        id=row.id,
        status=row.status,
        stage=row.stage,
        message_count=row.last_seq,
        messages=messages or [],
    )


# ---- endpoints --------------------------------------------------------------------
@router.post("/sessions", status_code=201)
def create_session(
    body: SessionRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> SessionOut:
    secret = visitor_secret(settings)
    limit_or_continue(
        limiter,
        "visitor-sessions",
        client_ip(request),
        settings.rate_limit_visitor_sessions,
    )
    try:
        set_tenant(session, body.tenant_id)
        key = repo.fetch_widget_key(session, body.tenant_id)
    finally:
        session.rollback()
    # Ek hi jawab har wajah ka: tenant nahi, key galat, band, origin allow-list me nahi.
    if (
        key is None
        or not key.enabled
        or not hmac.compare_digest(key.public_key.encode(), body.public_key.encode())
        or not origin_allowed(request.headers.get("origin"), key.allowed_origins)
    ):
        raise DENIED
    token, _expires = tokens.issue(
        secret, body.tenant_id, uuid4(), settings.visitor_token_ttl_seconds
    )
    return SessionOut(token=token, expires_in=settings.visitor_token_ttl_seconds)


@router.post("/conversations", status_code=201)
def create_conversation(
    visitor: VisitorDep, runtime: RuntimeDep
) -> PublicConversationOut:
    with brain_errors():
        row = runtime.conversations.create(
            visitor.tenant_id, visitor.actor, channel="chat"
        )
    return to_public(row)


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: UUID, visitor: VisitorDep, runtime: RuntimeDep
) -> PublicConversationOut:
    with brain_errors():
        view = runtime.conversations.history_for_owner(
            visitor.tenant_id, visitor.actor, conversation_id
        )
    messages = [
        PublicMessage(seq=m.seq, role=m.role, content=m.content or "")
        for m in view.messages
    ]
    return to_public(view.conversation, messages)


@router.post("/conversations/{conversation_id}/messages")
def send_message(
    conversation_id: UUID,
    body: PublicSendRequest,
    visitor: VisitorDep,
    runtime: RuntimeDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> SendMessageOut:
    # LLM kharcha: visitor par bhi, aur poore tenant par bhi (naye visitor banane se
    # hadd na toote).
    limit_or_continue(
        limiter,
        "visitor-messages",
        str(visitor.actor.user_id),
        settings.rate_limit_user_messages,
    )
    limit_or_continue(
        limiter,
        "visitor-tenant-messages",
        str(visitor.tenant_id),
        settings.rate_limit_visitor_tenant_messages,
    )
    with brain_errors():
        runtime.conversations.history_for_owner(
            visitor.tenant_id, visitor.actor, conversation_id, limit=1
        )
        outcome = runtime.turns.send_message(
            visitor.tenant_id,
            visitor.actor,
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


@router.post("/conversations/{conversation_id}/handoff")
def request_handoff(
    conversation_id: UUID, visitor: VisitorDep, runtime: RuntimeDep
) -> PublicConversationOut:
    with brain_errors():
        row = runtime.conversations.request_handoff(
            visitor.tenant_id, visitor.actor, conversation_id
        )
    return to_public(row)


@router.post("/conversations/{conversation_id}/close")
def close_conversation(
    conversation_id: UUID, visitor: VisitorDep, runtime: RuntimeDep
) -> PublicConversationOut:
    with brain_errors():
        # Ownership pehle: doosre visitor ko 403 nahi, baaki routes jaisa 404.
        runtime.conversations.history_for_owner(
            visitor.tenant_id, visitor.actor, conversation_id, limit=1
        )
        row = runtime.conversations.close(
            visitor.tenant_id, visitor.actor, conversation_id
        )
    return to_public(row)
