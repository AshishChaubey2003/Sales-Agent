"""Conversation tables ke SQL; har function ko tenant-set Session milti hai.

Har query me `tenant_id = :t` bhi likha hai (RLS ke upar doosri deewar). Sirf wahi
columns badalte hain jinki `app_runtime` ko grant hai (0016). Commit/rollback caller ka.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

DEFAULT_RETENTION_DAYS = 180


@dataclass(frozen=True)
class ConversationRow:
    id: UUID
    tenant_id: UUID
    channel: str
    status: str
    stage: str
    last_seq: int
    turn_lease_id: UUID | None
    turn_lease_until: datetime | None
    created_by_user_id: UUID | None
    started_at: datetime
    last_activity_at: datetime
    ended_at: datetime | None


@dataclass(frozen=True)
class IdempotencyRow:
    id: UUID
    status: str
    lease_until: datetime | None
    attempt: int
    request_hmac: bytes
    request_hmac_key_id: str
    customer_seq: int
    assistant_seq: int | None


@dataclass(frozen=True)
class MessageRow:
    seq: int
    role: str
    content_ciphertext: bytes | None
    content_key_id: str | None
    intent: str | None
    stage: str | None
    meta: dict[str, Any] | None
    tokens_in: int | None
    tokens_out: int | None
    latency_ms: int | None
    created_at: datetime


_CONVERSATION_COLUMNS = (
    "id, tenant_id, channel, status, stage, last_seq, turn_lease_id, "
    "turn_lease_until, created_by_user_id, started_at, last_activity_at, ended_at"
)
_MESSAGE_COLUMNS = (
    "seq, role, content_ciphertext, content_key_id, intent, stage, meta, "
    "tokens_in, tokens_out, latency_ms, created_at"
)


def _conversation(row: Any) -> ConversationRow:
    return ConversationRow(*row)


def insert_conversation(
    session: Session, *, tenant_id: UUID, user_id: UUID, channel: str
) -> ConversationRow:
    # expires_at tenant ke retention setting se; setting na mile to 180 din.
    row = session.execute(
        text(
            "INSERT INTO conversations (tenant_id, channel, created_by_user_id, "
            "expires_at) VALUES (:t, :ch, :u, now() + make_interval(days => "
            "coalesce((SELECT retention_messages_days FROM tenant_settings "
            "WHERE tenant_id = :t), :default))) "
            f"RETURNING {_CONVERSATION_COLUMNS}"  # nosec B608  # noqa: S608
        ),
        {
            "t": tenant_id,
            "ch": channel,
            "u": user_id,
            "default": DEFAULT_RETENTION_DAYS,
        },
    ).one()
    return _conversation(row)


def fetch_conversation(
    session: Session, tenant_id: UUID, conversation_id: UUID
) -> ConversationRow | None:
    row = session.execute(
        text(
            f"SELECT {_CONVERSATION_COLUMNS} FROM conversations "  # nosec B608  # noqa: S608
            "WHERE tenant_id = :t AND id = :c AND status <> 'purged'"
        ),
        {"t": tenant_id, "c": conversation_id},
    ).one_or_none()
    return _conversation(row) if row else None


def claim_lease(
    session: Session,
    tenant_id: UUID,
    conversation_id: UUID,
    lease_id: UUID,
    lease_seconds: float,
) -> ConversationRow | None:
    """Conditional UPDATE: row-lock leta hai; 0 rows = band, ya doosre ke paas lease."""
    row = session.execute(
        text(
            "UPDATE conversations SET turn_lease_id = :l, "
            "turn_lease_until = now() + make_interval(secs => :s), "
            "last_activity_at = now(), updated_at = now() "
            "WHERE tenant_id = :t AND id = :c AND status = 'active' "
            "AND (turn_lease_id IS NULL OR turn_lease_until < now()) "
            f"RETURNING {_CONVERSATION_COLUMNS}"  # nosec B608  # noqa: S608
        ),
        {"t": tenant_id, "c": conversation_id, "l": lease_id, "s": lease_seconds},
    ).one_or_none()
    return _conversation(row) if row else None


def release_lease(
    session: Session, tenant_id: UUID, conversation_id: UUID, lease_id: UUID
) -> bool:
    result = session.execute(
        text(
            "UPDATE conversations SET turn_lease_id = NULL, turn_lease_until = NULL, "
            "updated_at = now() WHERE tenant_id = :t AND id = :c "
            "AND turn_lease_id = :l"
        ),
        {"t": tenant_id, "c": conversation_id, "l": lease_id},
    )
    return bool(result.rowcount)  # pyright: ignore[reportAttributeAccessIssue]


def lease_seconds_left(session: Session, tenant_id: UUID, conversation_id: UUID) -> int:
    value = session.execute(
        text(
            "SELECT ceil(extract(epoch FROM (turn_lease_until - now()))) "
            "FROM conversations WHERE tenant_id = :t AND id = :c "
            "AND turn_lease_until IS NOT NULL"
        ),
        {"t": tenant_id, "c": conversation_id},
    ).scalar_one_or_none()
    return max(1, int(value)) if value is not None else 1


def lock_owned_lease(
    session: Session, tenant_id: UUID, conversation_id: UUID, lease_id: UUID
) -> ConversationRow | None:
    """Tx C: lease abhi bhi hamari AUR expire nahi hui, tabhi row (FOR UPDATE)."""
    row = session.execute(
        text(
            f"SELECT {_CONVERSATION_COLUMNS} FROM conversations "  # nosec B608  # noqa: S608
            "WHERE tenant_id = :t AND id = :c AND turn_lease_id = :l "
            "AND turn_lease_until > now() AND status = 'active' FOR UPDATE"
        ),
        {"t": tenant_id, "c": conversation_id, "l": lease_id},
    ).one_or_none()
    return _conversation(row) if row else None


def reserve_seq(session: Session, tenant_id: UUID, conversation_id: UUID) -> int:
    return session.execute(
        text(
            "UPDATE conversations SET last_seq = last_seq + 1, updated_at = now() "
            "WHERE tenant_id = :t AND id = :c RETURNING last_seq"
        ),
        {"t": tenant_id, "c": conversation_id},
    ).scalar_one()


def finalize_conversation(
    session: Session,
    *,
    tenant_id: UUID,
    conversation_id: UUID,
    stage: str,
    status: str,
) -> None:
    """Stage/status likho aur lease ek saath chhodo (Tx C)."""
    session.execute(
        text(
            "UPDATE conversations SET stage = :stage, status = :status, "
            "turn_lease_id = NULL, turn_lease_until = NULL, last_activity_at = now(), "
            "updated_at = now(), "
            "ended_at = CASE WHEN :status <> 'active' THEN now() ELSE ended_at END "
            "WHERE tenant_id = :t AND id = :c"
        ),
        {"t": tenant_id, "c": conversation_id, "stage": stage, "status": status},
    )


def close_conversation(
    session: Session, tenant_id: UUID, conversation_id: UUID
) -> ConversationRow | None:
    """Sirf active aur bina chalte turn ke (lease free/expired) band hoti hai."""
    row = session.execute(
        text(
            "UPDATE conversations SET status = 'closed', stage = 'closed', "
            "ended_at = now(), last_activity_at = now(), updated_at = now(), "
            "turn_lease_id = NULL, turn_lease_until = NULL "
            "WHERE tenant_id = :t AND id = :c AND status = 'active' "
            "AND (turn_lease_id IS NULL OR turn_lease_until < now()) "
            f"RETURNING {_CONVERSATION_COLUMNS}"  # nosec B608  # noqa: S608
        ),
        {"t": tenant_id, "c": conversation_id},
    ).one_or_none()
    return _conversation(row) if row else None


# ---- idempotency -------------------------------------------------------------


def sweep_orphans(session: Session, tenant_id: UUID, conversation_id: UUID) -> None:
    session.execute(
        text(
            "UPDATE idempotency_keys SET status = 'failed', lease_id = NULL, "
            "lease_until = NULL WHERE tenant_id = :t AND conversation_id = :c "
            "AND status = 'in_progress' AND lease_until < now()"
        ),
        {"t": tenant_id, "c": conversation_id},
    )


_IDEMPOTENCY_SELECT = (
    "SELECT id, status, lease_until, attempt, request_hmac, request_hmac_key_id, "
    "customer_seq, assistant_seq FROM idempotency_keys "
    "WHERE tenant_id = :t AND scope = 'message_send' AND key = :k"
)
_IDEMPOTENCY_PLAIN = text(_IDEMPOTENCY_SELECT)  # nosec B608
_IDEMPOTENCY_LOCKED = text(_IDEMPOTENCY_SELECT + " FOR UPDATE")  # nosec B608


def fetch_idempotency(
    session: Session, tenant_id: UUID, key: UUID, *, lock: bool
) -> IdempotencyRow | None:
    query = _IDEMPOTENCY_LOCKED if lock else _IDEMPOTENCY_PLAIN
    row = session.execute(query, {"t": tenant_id, "k": key}).one_or_none()
    if row is None:
        return None
    return IdempotencyRow(
        id=row[0],
        status=row[1],
        lease_until=row[2],
        attempt=row[3],
        request_hmac=bytes(row[4]),
        request_hmac_key_id=row[5],
        customer_seq=row[6],
        assistant_seq=row[7],
    )


def insert_idempotency(
    session: Session,
    *,
    tenant_id: UUID,
    key: UUID,
    conversation_id: UUID,
    request_hmac: bytes,
    key_id: str,
    lease_id: UUID,
    lease_seconds: float,
    customer_seq: int,
) -> None:
    session.execute(
        text(
            "INSERT INTO idempotency_keys (tenant_id, scope, key, conversation_id, "
            "request_hmac, request_hmac_key_id, status, lease_id, lease_until, "
            "attempt, customer_seq, expires_at) VALUES (:t, 'message_send', :k, :c, "
            ":h, :kid, 'in_progress', :l, now() + make_interval(secs => :s), 1, "
            ":seq, now() + interval '24 hours')"
        ),
        {
            "t": tenant_id,
            "k": key,
            "c": conversation_id,
            "h": request_hmac,
            "kid": key_id,
            "l": lease_id,
            "s": lease_seconds,
            "seq": customer_seq,
        },
    )


def takeover_idempotency(
    session: Session,
    row_id: UUID,
    tenant_id: UUID,
    lease_id: UUID,
    lease_seconds: float,
    *,
    bump_attempt: bool = True,
) -> None:
    """Failed/expired row par lease lo. attempt CHECK 1..3: teesre par bump nahi."""
    session.execute(
        text(
            "UPDATE idempotency_keys SET lease_id = :l, "
            "lease_until = now() + make_interval(secs => :s), "
            "attempt = attempt + CASE WHEN :bump THEN 1 ELSE 0 END, "
            "status = 'in_progress' "
            "WHERE tenant_id = :t AND id = :id "
            "AND (status = 'failed' OR lease_until < now())"
        ),
        {
            "id": row_id,
            "t": tenant_id,
            "l": lease_id,
            "s": lease_seconds,
            "bump": bump_attempt,
        },
    )


def finish_idempotency(
    session: Session,
    *,
    tenant_id: UUID,
    key: UUID,
    lease_id: UUID,
    assistant_seq: int,
) -> bool:
    result = session.execute(
        text(
            "UPDATE idempotency_keys SET status = 'done', lease_id = NULL, "
            "lease_until = NULL, assistant_seq = :a WHERE tenant_id = :t "
            "AND scope = 'message_send' AND key = :k AND status = 'in_progress' "
            "AND lease_id = :l AND lease_until > now()"
        ),
        {"t": tenant_id, "k": key, "l": lease_id, "a": assistant_seq},
    )
    return bool(result.rowcount)  # pyright: ignore[reportAttributeAccessIssue]


def fail_idempotency(
    session: Session, tenant_id: UUID, key: UUID, lease_id: UUID
) -> None:
    session.execute(
        text(
            "UPDATE idempotency_keys SET status = 'failed', lease_id = NULL, "
            "lease_until = NULL WHERE tenant_id = :t AND scope = 'message_send' "
            "AND key = :k AND status = 'in_progress' AND lease_id = :l"
        ),
        {"t": tenant_id, "k": key, "l": lease_id},
    )


# ---- messages ----------------------------------------------------------------


def insert_message(
    session: Session,
    *,
    tenant_id: UUID,
    conversation_id: UUID,
    seq: int,
    role: str,
    ciphertext: bytes,
    key_id: str,
    client_message_id: UUID | None = None,
    responds_to_seq: int | None = None,
    intent: str | None = None,
    stage: str | None = None,
    meta_json: str | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    latency_ms: int | None = None,
) -> None:
    session.execute(
        text(
            "INSERT INTO messages (tenant_id, conversation_id, seq, role, "
            "client_message_id, responds_to_seq, content_ciphertext, content_key_id, "
            "intent, stage, meta, tokens_in, tokens_out, latency_ms) VALUES "
            "(:t, :c, :seq, :role, :cm, :rt, :ct, :kid, :intent, :stage, "
            "CAST(:meta AS jsonb), :ti, :to, :lat)"
        ),
        {
            "t": tenant_id,
            "c": conversation_id,
            "seq": seq,
            "role": role,
            "cm": client_message_id,
            "rt": responds_to_seq,
            "ct": ciphertext,
            "kid": key_id,
            "intent": intent,
            "stage": stage,
            "meta": meta_json,
            "ti": tokens_in,
            "to": tokens_out,
            "lat": latency_ms,
        },
    )


def fetch_message(
    session: Session, tenant_id: UUID, conversation_id: UUID, seq: int
) -> MessageRow | None:
    row = session.execute(
        text(
            f"SELECT {_MESSAGE_COLUMNS} FROM messages "  # nosec B608  # noqa: S608
            "WHERE tenant_id = :t AND conversation_id = :c AND seq = :s"
        ),
        {"t": tenant_id, "c": conversation_id, "s": seq},
    ).one_or_none()
    return MessageRow(*row) if row else None


def fetch_customer_seq_by_client_id(
    session: Session, tenant_id: UUID, conversation_id: UUID, client_message_id: UUID
) -> int | None:
    return session.execute(
        text(
            "SELECT seq FROM messages WHERE tenant_id = :t AND conversation_id = :c "
            "AND client_message_id = :k"
        ),
        {"t": tenant_id, "c": conversation_id, "k": client_message_id},
    ).scalar_one_or_none()


def fetch_reply_seq(
    session: Session, tenant_id: UUID, conversation_id: UUID, customer_seq: int
) -> int | None:
    return session.execute(
        text(
            "SELECT seq FROM messages WHERE tenant_id = :t AND conversation_id = :c "
            "AND responds_to_seq = :s AND role = 'assistant'"
        ),
        {"t": tenant_id, "c": conversation_id, "s": customer_seq},
    ).scalar_one_or_none()


def fetch_window(
    session: Session, tenant_id: UUID, conversation_id: UUID, limit: int, up_to_seq: int
) -> list[MessageRow]:
    """Aakhri `limit` customer/assistant messages (purane pehle), up_to_seq tak."""
    rows = session.execute(
        text(
            f"SELECT {_MESSAGE_COLUMNS} FROM messages "  # nosec B608  # noqa: S608
            "WHERE tenant_id = :t AND conversation_id = :c AND seq <= :u "
            "AND role IN ('customer', 'assistant') ORDER BY seq DESC LIMIT :n"
        ),
        {"t": tenant_id, "c": conversation_id, "n": limit, "u": up_to_seq},
    ).all()
    return [MessageRow(*r) for r in reversed(rows)]


def insert_handoff(
    session: Session,
    *,
    tenant_id: UUID,
    conversation_id: UUID,
    reason: str,
    message_seq: int | None,
    request_id: str | None,
) -> None:
    session.execute(
        text(
            "INSERT INTO handoff_events (tenant_id, conversation_id, reason, "
            "message_seq, audit_request_id) VALUES (:t, :c, :r, :m, :rid)"
        ),
        {
            "t": tenant_id,
            "c": conversation_id,
            "r": reason,
            "m": message_seq,
            "rid": request_id,
        },
    )
