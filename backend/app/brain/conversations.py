"""Conversation ke create / retrieve / close, ownership aur tenant ke saath.

Har method apni transaction me `set_tenant` lagata hai; kisi doosre tenant ki
conversation RLS ki wajah se "nahi mili" hoti hai. Isi tenant ki par doosre user ki
conversation `ConversationForbidden` deti hai (jab tak `conversations.read_all` na ho).
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.brain import repository as repo
from app.brain.errors import (
    ConversationClosed,
    ConversationNotFound,
    InvalidInput,
    TurnInProgress,
)
from app.brain.lifecycle import (
    PERM_CHAT,
    PERM_READ,
    PERM_READ_ALL,
    Actor,
    require_owner_or_reader,
    require_permission,
    require_transition,
)
from app.brain.stages import Status
from app.crypto import KeyProvider, decrypt
from app.database.audit import record_audit_event
from app.database.tenant_context import set_tenant
from app.request_context import get_request_id

logger = logging.getLogger("app.brain.conversations")

CHANNELS = frozenset({"internal", "chat"})  # voice P5 me
MESSAGE_PAGE = 50

SessionFactory = Callable[[], Session]


@contextmanager
def tenant_tx(factory: SessionFactory, tenant_id: UUID) -> Iterator[Session]:
    """Ek chhoti transaction: tenant set, clean exit par commit, error par rollback."""
    with factory() as session, session.begin():
        set_tenant(session, tenant_id)
        yield session


def message_row_key(conversation_id: UUID, seq: int) -> str:
    """messages.content_ciphertext ka AAD row_key (design G)."""
    return f"{conversation_id}|{seq}"


@dataclass(frozen=True)
class MessageView:
    seq: int
    role: str
    content: str | None  # redacted par None
    intent: str | None
    stage: str | None


@dataclass(frozen=True)
class ConversationView:
    conversation: repo.ConversationRow
    messages: list[MessageView]
    redacted: bool


class ConversationService:
    def __init__(
        self, session_factory: SessionFactory, keys: KeyProvider | None
    ) -> None:
        self._factory = session_factory
        self._keys = keys

    def create(
        self, tenant_id: UUID, actor: Actor, channel: str = "internal"
    ) -> repo.ConversationRow:
        require_permission(actor, PERM_CHAT)
        if channel not in CHANNELS:
            raise InvalidInput("unsupported channel")
        with tenant_tx(self._factory, tenant_id) as session:
            row = repo.insert_conversation(
                session, tenant_id=tenant_id, user_id=actor.user_id, channel=channel
            )
            self._audit(session, tenant_id, actor, "conversation.create", row.id, {})
        logger.info("conversation created", extra={"tenant_id": str(tenant_id)})
        return row

    def get(
        self,
        tenant_id: UUID,
        actor: Actor,
        conversation_id: UUID,
        *,
        include_messages: bool = False,
        before_seq: int | None = None,
        limit: int = MESSAGE_PAGE,
    ) -> ConversationView:
        require_permission(actor, PERM_READ)
        with tenant_tx(self._factory, tenant_id) as session:
            row = repo.fetch_conversation(session, tenant_id, conversation_id)
            if row is None:
                raise ConversationNotFound("conversation not found")
            require_owner_or_reader(actor, row.created_by_user_id)
            full = PERM_READ_ALL in actor.permissions
            messages: list[MessageView] = []
            if include_messages:
                messages = self._messages(
                    session, tenant_id, row, full, before_seq, min(limit, MESSAGE_PAGE)
                )
            if full:  # poora transcript padhna audit hota hai
                self._audit(
                    session,
                    tenant_id,
                    actor,
                    "conversation.read",
                    row.id,
                    {"messages": len(messages)},
                )
        return ConversationView(conversation=row, messages=messages, redacted=not full)

    def list_for(
        self,
        tenant_id: UUID,
        actor: Actor,
        *,
        status: str | None = None,
        limit: int = MESSAGE_PAGE,
        offset: int = 0,
    ) -> list[repo.ConversationRow]:
        """Sirf metadata. `read_all` wale ko saari, baaki ko apni conversations."""
        require_permission(actor, PERM_READ)
        owner = None if PERM_READ_ALL in actor.permissions else actor.user_id
        with tenant_tx(self._factory, tenant_id) as session:
            return repo.list_conversations(
                session,
                tenant_id,
                owner_id=owner,
                status=status,
                limit=limit,
                offset=offset,
            )

    def close(
        self, tenant_id: UUID, actor: Actor, conversation_id: UUID
    ) -> repo.ConversationRow:
        require_permission(actor, PERM_CHAT)
        with tenant_tx(self._factory, tenant_id) as session:
            row = repo.fetch_conversation(session, tenant_id, conversation_id)
            if row is None:
                raise ConversationNotFound("conversation not found")
            require_owner_or_reader(actor, row.created_by_user_id)
            require_status_open(row)
            closed = repo.close_conversation(session, tenant_id, conversation_id)
            if closed is None:  # active hai par turn chal raha hai
                left = repo.lease_seconds_left(session, tenant_id, conversation_id)
                raise TurnInProgress("a turn is running", retry_after=left)
            self._audit(session, tenant_id, actor, "conversation.close", row.id, {})
        return closed

    def history_for_owner(
        self,
        tenant_id: UUID,
        actor: Actor,
        conversation_id: UUID,
        *,
        limit: int = MESSAGE_PAGE,
    ) -> ConversationView:
        """Visitor ke liye: sirf apni conversation, customer/assistant text, bina audit.

        `read_all` se alag: yahan ownership hamesha dekhi jati hai, koi bypass nahi.
        """
        require_permission(actor, PERM_CHAT)
        with tenant_tx(self._factory, tenant_id) as session:
            row = repo.fetch_conversation(session, tenant_id, conversation_id)
            if row is None:
                raise ConversationNotFound("conversation not found")
            if row.created_by_user_id != actor.user_id:
                raise ConversationNotFound("conversation not found")
            messages = self._messages(
                session, tenant_id, row, True, None, min(limit, MESSAGE_PAGE)
            )
        return ConversationView(conversation=row, messages=messages, redacted=False)

    def request_handoff(
        self, tenant_id: UUID, actor: Actor, conversation_id: UUID
    ) -> repo.ConversationRow:
        """Customer manga insaan se baat: conversation `handed_off` + handoff event."""
        require_permission(actor, PERM_CHAT)
        with tenant_tx(self._factory, tenant_id) as session:
            row = repo.fetch_conversation(session, tenant_id, conversation_id)
            if row is None or row.created_by_user_id != actor.user_id:
                raise ConversationNotFound("conversation not found")
            require_status_open(row)
            moved = repo.hand_off_conversation(session, tenant_id, conversation_id)
            if moved is None:  # active hai par turn chal raha hai
                left = repo.lease_seconds_left(session, tenant_id, conversation_id)
                raise TurnInProgress("a turn is running", retry_after=left)
            repo.insert_handoff(
                session,
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                reason="customer_request",
                message_seq=row.last_seq or None,
                request_id=get_request_id(),
            )
            self._audit(session, tenant_id, actor, "conversation.handoff", row.id, {})
        return moved

    def _messages(
        self,
        session: Session,
        tenant_id: UUID,
        row: repo.ConversationRow,
        full: bool,
        before_seq: int | None,
        limit: int,
    ) -> list[MessageView]:
        upper = (before_seq - 1) if before_seq else row.last_seq
        rows = repo.fetch_window(session, tenant_id, row.id, limit, upper)
        views: list[MessageView] = []
        for m in rows:
            content: str | None = None
            if full and m.content_ciphertext is not None and m.content_key_id:
                if self._keys is None:
                    raise InvalidInput("encryption keys are not configured")
                content = decrypt(
                    self._keys,
                    m.content_ciphertext,
                    m.content_key_id,
                    tenant_id=tenant_id,
                    table="messages",
                    column="content_ciphertext",
                    row_key=message_row_key(row.id, m.seq),
                ).decode()
            views.append(MessageView(m.seq, m.role, content, m.intent, m.stage))
        return views

    @staticmethod
    def _audit(
        session: Session,
        tenant_id: UUID,
        actor: Actor,
        action: str,
        conversation_id: UUID,
        detail: dict[str, Any],
    ) -> None:
        record_audit_event(
            session,
            tenant_id=tenant_id,
            actor_type="user",
            actor_user_id=actor.user_id,
            action=action,
            resource_type="conversation",
            resource_id=str(conversation_id),
            request_id=get_request_id(),
            detail=detail,
        )


def require_status_open(row: repo.ConversationRow) -> None:
    if row.status != Status.ACTIVE.value:
        raise ConversationClosed("conversation is not active")
    require_transition(Status.ACTIVE, Status.CLOSED)
