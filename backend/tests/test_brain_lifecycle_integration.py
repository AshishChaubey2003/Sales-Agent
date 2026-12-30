"""Conversation lifecycle + turn engine, real Postgres par (app_runtime, RLS ke saath).

INTEGRATION_DB=1 chahiye; sirf sandbox/CI database, owner ki kabhi nahi. LLM hamesha
FakeProvider hai (koi network ya paid call nahi). Lease expiry superuser se
`turn_lease_until` badal kar test hoti hai, sleep se nahi.
"""

import base64
import json
import logging
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from app.brain.conversations import ConversationService
from app.brain.errors import (
    ConversationClosed,
    ConversationForbidden,
    ConversationNotFound,
    DuplicateUnresolved,
    IdempotencyMismatch,
    InvalidInput,
    PermissionDenied,
    Superseded,
    TurnInProgress,
)
from app.brain.lifecycle import Actor
from app.brain.llm import FakeProvider, LlmError, LlmErrorKind
from app.brain.planning import HANDOFF_REPLY
from app.brain.tools import ToolContext, ToolKind, ToolRegistry, ToolSpec
from app.brain.turn import TurnService
from app.config import BootstrapSettings, Settings
from app.crypto import KeyProvider, load_key_provider
from app.database.session import build_database_url, build_runtime_database_url

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

SLUGS = "('p5d-a', 'p5d-b')"
CHAT = frozenset({"sales_brain.chat", "conversations.read", "business.read"})
READER = frozenset({"conversations.read", "conversations.read_all"})
CUSTOMER_TEXT = "please call me back about the oak chair"
WIPE = (
    "lead_events",
    "leads",
    "consent_records",
    "handoff_events",
    "conversation_summaries",
    "messages",
    "idempotency_keys",
    "conversations",
    "audit_events",
    "products",
)


def plan(intent: str = "greet", reply: str = "Hello!", calls: list[Any] | None = None):
    return json.dumps({"intent": intent, "reply": reply, "tool_calls": calls or []})


def _wipe(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        scope = f"tenant_id IN (SELECT id FROM tenants WHERE slug IN {SLUGS})"
        for table in WIPE:
            conn.exec_driver_sql(f"DELETE FROM {table} WHERE {scope}")  # noqa: S608
        conn.exec_driver_sql(f"DELETE FROM tenants WHERE slug IN {SLUGS}")


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    engine = create_engine(build_database_url(BootstrapSettings(_env_file=None)))  # pyright: ignore[reportCallIssue]
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime() -> Iterator[Engine]:
    engine = create_engine(
        build_runtime_database_url(Settings(_env_file=None)),  # pyright: ignore[reportCallIssue]
        pool_size=6,
        max_overflow=0,
    )
    yield engine
    engine.dispose()


@pytest.fixture
def tenants(superuser: Engine) -> Iterator[dict[str, UUID]]:
    _wipe(superuser)
    with superuser.begin() as conn:
        rows = conn.execute(
            text(
                "INSERT INTO tenants (slug, name) VALUES ('p5d-a', 'A'), "
                "('p5d-b', 'B') RETURNING slug, id"
            )
        ).all()
    yield {slug.split("-")[1]: tid for slug, tid in rows}
    _wipe(superuser)


@pytest.fixture
def keys(tmp_path: Path) -> KeyProvider:
    def mat() -> str:
        return base64.b64encode(os.urandom(32)).decode()

    doc = {
        "version": 1,
        "keys": {"current": "d1", "items": {"d1": {"material": mat()}}},
        "index_root": {"current": "i1", "items": {"i1": {"material": mat()}}},
    }
    path = tmp_path / "keys.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    os.chmod(path, 0o600)
    return load_key_provider(path)


class Nothing(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Hours(BaseModel):
    ok: bool = True


class World:
    """Ek test ka poora setup: services, fake provider, tool-call counter."""

    def __init__(
        self,
        runtime: Engine,
        keys: KeyProvider,
        provider: FakeProvider,
        *,
        lease: float = 120.0,
    ) -> None:
        self.runtime = runtime
        self.calls: list[int] = []

        def hours(ctx: ToolContext, args: Nothing) -> Hours:
            self.calls.append(1)
            return Hours()

        spec = ToolSpec(
            name="get_business_hours",
            description="fake",
            input_model=Nothing,
            output_model=Hours,
            handler=hours,
            permission="business.read",
            kind=ToolKind.READ,
        )
        self.registry = ToolRegistry([spec], session_factory=lambda: Session(runtime))
        self.provider = provider
        self.conversations = ConversationService(lambda: Session(runtime), keys)
        self.turns = TurnService(
            lambda: Session(runtime), keys, provider, self.registry, lease_seconds=lease
        )

    def close(self) -> None:
        self.registry.close()


@pytest.fixture
def make_world(runtime: Engine, keys: KeyProvider) -> Iterator[Any]:
    worlds: list[World] = []

    def build(script: list[Any] | None = None, **kw: Any) -> World:
        world = World(runtime, keys, FakeProvider(script or []), **kw)
        worlds.append(world)
        return world

    yield build
    for world in worlds:
        world.close()
    assert runtime.pool.checkedout() == 0  # type: ignore[attr-defined]


def actor(perms: frozenset[str] = CHAT) -> Actor:
    return Actor(user_id=uuid4(), permissions=perms)


def sql(superuser: Engine, query: str, **params: Any) -> list[Any]:
    with superuser.begin() as conn:
        result = conn.execute(text(query), params)
        return list(result.all()) if result.returns_rows else []


def conv_row(superuser: Engine, cid: UUID) -> Any:
    return sql(
        superuser,
        "SELECT status, stage, last_seq, turn_lease_id, turn_lease_until "
        "FROM conversations WHERE id = :c",
        c=cid,
    )[0]


# ---------------- A. conversation operations ----------------


def test_create_get_close_with_audit(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    assert row.status == "active" and row.stage == "greeting"
    assert w.conversations.get(t, me, row.id).conversation.id == row.id
    closed = w.conversations.close(t, me, row.id)
    assert closed.status == "closed"
    actions = sql(
        superuser, "SELECT action FROM audit_events WHERE tenant_id = :t", t=t
    )
    assert {a[0] for a in actions} >= {"conversation.create", "conversation.close"}
    with pytest.raises(ConversationClosed):
        w.conversations.close(t, me, row.id)


def test_permissions_are_checked_before_touching_data(
    tenants: dict[str, UUID], make_world: Any
) -> None:
    w, t = make_world(), tenants["a"]
    with pytest.raises(PermissionDenied):
        w.conversations.create(t, actor(frozenset()))
    with pytest.raises(InvalidInput):
        w.conversations.create(t, actor(), channel="voice")
    with pytest.raises(PermissionDenied):
        w.turns.send_message(t, actor(frozenset()), uuid4(), uuid4(), "hi")


def test_other_tenant_cannot_see_or_use_a_conversation(
    tenants: dict[str, UUID], make_world: Any
) -> None:
    w, me = make_world([plan()]), actor()
    row = w.conversations.create(tenants["a"], me)
    # RLS: tenant b ke liye conversation hai hi nahi; actor wahi user ho tab bhi
    with pytest.raises(ConversationNotFound):
        w.conversations.get(tenants["b"], me, row.id)
    with pytest.raises(ConversationNotFound):
        w.conversations.close(tenants["b"], me, row.id)
    with pytest.raises(ConversationNotFound):
        w.turns.send_message(tenants["b"], me, row.id, uuid4(), "hello")
    assert w.provider.requests == []  # LLM tak pahunchi hi nahi


def test_non_owner_forbidden_but_reader_sees_decrypted_transcript(
    tenants: dict[str, UUID], make_world: Any
) -> None:
    w, owner, t = make_world([plan(reply="hi back")]), actor(), tenants["a"]
    row = w.conversations.create(t, owner)
    w.turns.send_message(t, owner, row.id, uuid4(), CUSTOMER_TEXT)
    other = actor()
    with pytest.raises(ConversationForbidden):
        w.conversations.get(t, other, row.id)
    with pytest.raises(ConversationForbidden):
        w.conversations.close(t, other, row.id)
    with pytest.raises(ConversationForbidden):
        w.turns.send_message(t, other, row.id, uuid4(), "x")
    mine = w.conversations.get(t, owner, row.id, include_messages=True)
    assert mine.redacted and [m.content for m in mine.messages] == [None, None]
    full = w.conversations.get(t, actor(READER), row.id, include_messages=True)
    assert not full.redacted
    assert [m.content for m in full.messages] == [CUSTOMER_TEXT, "hi back"]


# ---------------- B. turn lifecycle ----------------


def test_turn_happy_path_stores_encrypted_pair_and_releases_lease(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world([plan("ask_catalog", "We have chairs.")]),
        actor(),
        tenants["a"],
    )
    row = w.conversations.create(t, me)
    key = uuid4()
    out = w.turns.send_message(t, me, row.id, key, f"  {CUSTOMER_TEXT}  ")
    assert (out.customer_seq, out.assistant_seq, out.replayed) == (1, 2, False)
    assert out.reply == "We have chairs." and out.stage == "discovery"
    state = conv_row(superuser, row.id)
    assert state.stage == "discovery" and state.status == "active"
    assert state.last_seq == 2 and state.turn_lease_id is None
    blobs = sql(
        superuser,
        "SELECT role, content_ciphertext, responds_to_seq FROM messages "
        "WHERE conversation_id = :c ORDER BY seq",
        c=row.id,
    )
    assert [b[0] for b in blobs] == ["customer", "assistant"] and blobs[1][2] == 1
    assert all(CUSTOMER_TEXT.encode() not in bytes(b[1]) for b in blobs)
    idem = sql(
        superuser, "SELECT status, attempt FROM idempotency_keys WHERE key = :k", k=key
    )
    assert tuple(idem[0]) == ("done", 1)
    # model ko customer ka (strip kiya) text hi mila, hamare system prompt ke saath
    sent = w.provider.requests[0].messages
    assert sent[-1].role == "user" and sent[-1].content == CUSTOMER_TEXT


def test_input_validation(tenants: dict[str, UUID], make_world: Any) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    for bad in ("", "   \n", "x" * 4001):
        with pytest.raises(InvalidInput):
            w.turns.send_message(t, me, row.id, uuid4(), bad)
    assert w.provider.requests == []


def test_closing_intent_moves_status_and_blocks_further_turns(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world([plan("farewell", "Bye!")]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    key = uuid4()
    first = w.turns.send_message(t, me, row.id, key, "thanks, bye")
    assert conv_row(superuser, row.id).status == "closed" and first.stage == "closed"
    with pytest.raises(ConversationClosed):
        w.turns.send_message(t, me, row.id, uuid4(), "one more")
    again = w.turns.send_message(t, me, row.id, key, "thanks, bye")  # replay chalta hai
    assert again.replayed and again.reply == "Bye!"


def test_tool_budget_four_calls_two_rounds(
    tenants: dict[str, UUID], make_world: Any
) -> None:
    call = {"name": "get_business_hours", "args": {}}
    script = [
        plan("ask_hours", "", [call] * 4),
        plan("ask_hours", "", [call] * 2),  # dusra round: budget khatam
        plan("ask_hours", "Open 9 to 5."),
    ]
    w, me, t = make_world(script), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    out = w.turns.send_message(t, me, row.id, uuid4(), "hours?")
    assert (
        len(w.calls) == 4 and out.tool_calls_used == 4
    )  # 5va-6th handler tak nahi gaya
    assert out.reply == "Open 9 to 5." and out.handoff_reason is None


def test_llm_cannot_pick_stage_or_unknown_tool(
    tenants: dict[str, UUID], make_world: Any
) -> None:
    bad_stage = json.dumps(
        {"intent": "greet", "reply": "x", "stage": "closed", "tool_calls": []}
    )
    w, me, t = make_world([bad_stage, bad_stage]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    out = w.turns.send_message(t, me, row.id, uuid4(), "hello")
    assert out.handoff_reason == "validation_failed" and out.reply == HANDOFF_REPLY
    call = {"name": "delete_everything", "args": {}}
    w2 = make_world([plan("ask_hours", "", [call]), plan("ask_hours", "Sorry.")])
    row2 = w2.conversations.create(t, me)
    done = w2.turns.send_message(t, me, row2.id, uuid4(), "hello")
    assert done.reply == "Sorry." and w2.calls == [] and done.tool_calls_used <= 1


# ---------------- LLM failures ----------------


@pytest.mark.parametrize(
    "script,reason",
    [
        ([LlmError(LlmErrorKind.TIMEOUT)], "llm_unavailable"),
        ([LlmError(LlmErrorKind.UNAVAILABLE)], "llm_unavailable"),
        (["not json", "{}"], "validation_failed"),
    ],
)
def test_llm_failure_ends_in_system_handoff_not_an_error(
    tenants: dict[str, UUID],
    make_world: Any,
    superuser: Engine,
    script: list[Any],
    reason: str,
) -> None:
    w, me, t = make_world(script), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    out = w.turns.send_message(t, me, row.id, uuid4(), "hello")
    assert out.handoff_reason == reason and out.reply == HANDOFF_REPLY
    state = conv_row(superuser, row.id)
    assert (state.status, state.stage, state.turn_lease_id) == (
        "handed_off",
        "human_handoff",
        None,
    )
    handoffs = sql(
        superuser,
        "SELECT reason FROM handoff_events WHERE conversation_id = :c",
        c=row.id,
    )
    assert [h[0] for h in handoffs] == [reason]


def test_invalid_first_reply_is_retried_once(
    tenants: dict[str, UUID], make_world: Any
) -> None:
    w, me, t = make_world(["garbage", plan(reply="ok")]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    out = w.turns.send_message(t, me, row.id, uuid4(), "hi")
    assert out.reply == "ok" and len(w.provider.requests) == 2


# ---------------- C. lease, idempotency, failure ----------------


def test_duplicate_key_replays_and_never_calls_llm_again(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world([plan(reply="once")]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    key = uuid4()
    first = w.turns.send_message(t, me, row.id, key, "hello")
    second = w.turns.send_message(t, me, row.id, key, "hello")
    assert second.replayed and not first.replayed
    assert (second.customer_seq, second.assistant_seq) == (1, 2)
    assert second.reply == "once" and len(w.provider.requests) == 1
    assert conv_row(superuser, row.id).turn_lease_id is None
    assert conv_row(superuser, row.id).last_seq == 2  # kuch dobara nahi likha


def test_same_key_different_text_is_rejected(
    tenants: dict[str, UUID], make_world: Any
) -> None:
    w, me, t = make_world([plan()]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    key = uuid4()
    w.turns.send_message(t, me, row.id, key, "hello")
    with pytest.raises(IdempotencyMismatch):
        w.turns.send_message(t, me, row.id, key, "something else")


def test_live_lease_gives_turn_in_progress_and_expired_lease_is_reclaimed(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world([plan(reply="after expiry")]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    sql(
        superuser,
        "UPDATE conversations SET turn_lease_id = gen_random_uuid(), "
        "turn_lease_until = now() + interval '1 hour' WHERE id = :c",
        c=row.id,
    )
    with pytest.raises(TurnInProgress) as busy:
        w.turns.send_message(t, me, row.id, uuid4(), "hello")
    assert busy.value.retry_after and busy.value.retry_after > 0
    with pytest.raises(TurnInProgress):  # band karna bhi turn chalte me nahi
        w.conversations.close(t, me, row.id)
    assert conv_row(superuser, row.id).last_seq == 0  # rollback: kuch nahi likha
    sql(
        superuser,
        "UPDATE conversations SET turn_lease_until = now() - interval '1 second' "
        "WHERE id = :c",
        c=row.id,
    )
    out = w.turns.send_message(t, me, row.id, uuid4(), "hello")
    assert out.reply == "after expiry"


def test_concurrent_turn_is_refused_while_first_is_running(
    tenants: dict[str, UUID], make_world: Any, runtime: Engine
) -> None:
    started, release = threading.Event(), threading.Event()

    class Gate(FakeProvider):
        def complete(self, request: Any) -> Any:
            started.set()
            assert release.wait(10)
            return super().complete(request)

    w, me, t = make_world(), actor(), tenants["a"]
    w.provider = Gate([plan(reply="slow")])
    w.turns = TurnService(
        lambda: Session(runtime),
        w.turns._keys,
        w.provider,
        w.registry,  # pyright: ignore[reportPrivateUsage]
    )
    row = w.conversations.create(t, me)
    box: dict[str, Any] = {}

    def run() -> None:
        box["out"] = w.turns.send_message(t, me, row.id, uuid4(), "first")

    thread = threading.Thread(target=run)
    thread.start()
    assert started.wait(10)
    # Phase B me koi DB connection nahi pakda: pool khali hai
    assert runtime.pool.checkedout() == 0  # type: ignore[attr-defined]
    with pytest.raises(TurnInProgress):
        w.turns.send_message(t, me, row.id, uuid4(), "second")
    release.set()
    thread.join(10)
    assert box["out"].reply == "slow"
    third = w.turns.send_message(t, me, row.id, uuid4(), "third")  # ab free
    assert (third.customer_seq, third.assistant_seq) == (3, 4)


def test_failed_turn_cleans_up_and_retry_takes_over_without_duplicate_message(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    class Boom(FakeProvider):
        def complete(self, request: Any) -> Any:
            raise RuntimeError("provider bug")

    w, me, t = make_world(), actor(), tenants["a"]
    w.provider = Boom()
    w.turns = TurnService(
        lambda: Session(w.runtime),
        w.turns._keys,
        w.provider,
        w.registry,  # pyright: ignore[reportPrivateUsage]
    )
    row = w.conversations.create(t, me)
    key = uuid4()
    with pytest.raises(RuntimeError):
        w.turns.send_message(t, me, row.id, key, "hello")
    state = conv_row(superuser, row.id)
    assert state.turn_lease_id is None and state.last_seq == 1  # customer msg bachi
    assert tuple(
        sql(
            superuser,
            "SELECT status, attempt FROM idempotency_keys WHERE key=:k",
            k=key,
        )[0]
    ) == ("failed", 1)
    w.turns = TurnService(
        lambda: Session(w.runtime),
        w.turns._keys,
        FakeProvider([plan(reply="ok")]),
        w.registry,  # pyright: ignore[reportPrivateUsage]
    )
    out = w.turns.send_message(t, me, row.id, key, "hello")
    assert (out.customer_seq, out.assistant_seq, out.reply) == (1, 2, "ok")
    count = sql(
        superuser,
        "SELECT count(*) FROM messages WHERE conversation_id=:c AND role='customer'",
        c=row.id,
    )[0][0]
    assert count == 1
    assert tuple(
        sql(
            superuser,
            "SELECT status, attempt FROM idempotency_keys WHERE key=:k",
            k=key,
        )[0]
    ) == ("done", 2)


def test_after_three_failed_attempts_a_fixed_handoff_is_given_without_llm(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    class Boom(FakeProvider):
        def complete(self, request: Any) -> Any:
            raise RuntimeError("provider bug")

    w, me, t = make_world(), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    key = uuid4()
    boom = Boom()
    for _ in range(3):
        w.turns = TurnService(
            lambda: Session(w.runtime),
            w.turns._keys,
            boom,
            w.registry,  # pyright: ignore[reportPrivateUsage]
        )
        with pytest.raises(RuntimeError):
            w.turns.send_message(t, me, row.id, key, "hello")
    good = FakeProvider([plan()])
    w.turns = TurnService(
        lambda: Session(w.runtime),
        w.turns._keys,
        good,
        w.registry,  # pyright: ignore[reportPrivateUsage]
    )
    out = w.turns.send_message(t, me, row.id, key, "hello")
    assert out.handoff_reason == "attempts_exhausted" and out.reply == HANDOFF_REPLY
    assert good.requests == []
    assert conv_row(superuser, row.id).status == "handed_off"
    assert tuple(
        sql(
            superuser,
            "SELECT status, attempt FROM idempotency_keys WHERE key=:k",
            k=key,
        )[0]
    ) == ("done", 3)


def test_lost_lease_is_superseded_and_writes_nothing(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    holder: dict[str, UUID] = {}

    class Stealer(FakeProvider):
        def complete(self, request: Any) -> Any:
            sql(
                superuser,
                "UPDATE conversations SET turn_lease_id = gen_random_uuid() "
                "WHERE id = :c",
                c=holder["cid"],
            )
            return super().complete(request)

    w, me, t = make_world(), actor(), tenants["a"]
    w.turns = TurnService(
        lambda: Session(w.runtime),
        w.turns._keys,
        Stealer([plan()]),
        w.registry,  # pyright: ignore[reportPrivateUsage]
    )
    row = w.conversations.create(t, me)
    holder["cid"] = row.id
    with pytest.raises(Superseded):
        w.turns.send_message(t, me, row.id, uuid4(), "hello")
    assert conv_row(superuser, row.id).last_seq == 1  # sirf customer message
    roles = sql(
        superuser, "SELECT role FROM messages WHERE conversation_id=:c", c=row.id
    )
    assert [r[0] for r in roles] == ["customer"]


def test_purged_idempotency_row_falls_back_to_stored_pair(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world([plan(reply="kept")]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    key = uuid4()
    w.turns.send_message(t, me, row.id, key, "hello")
    with superuser.begin() as conn:
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        conn.execute(text("DELETE FROM idempotency_keys WHERE key = :k"), {"k": key})
    again = w.turns.send_message(t, me, row.id, key, "hello")
    assert again.replayed and again.reply == "kept" and len(w.provider.requests) == 1
    # customer message hai par jawab kabhi nahi bana: dobara chalane se mana
    sql(
        superuser,
        "UPDATE conversations SET status = status WHERE id = :c",
        c=row.id,
    )
    orphan = uuid4()
    with pytest.raises(DuplicateUnresolved):
        _orphan_customer_only(w, superuser, t, me, row.id, orphan)


def _orphan_customer_only(
    w: World, superuser: Engine, t: UUID, me: Actor, cid: UUID, key: UUID
) -> None:
    from app.brain import repository as repo
    from app.crypto import encrypt

    with Session(w.runtime) as s, s.begin():
        from app.database.tenant_context import set_tenant

        set_tenant(s, t)
        seq = repo.reserve_seq(s, t, cid)
        blob, kid = encrypt(
            w.turns._keys,  # pyright: ignore[reportPrivateUsage]
            "lost",
            tenant_id=t,
            table="messages",
            column="content_ciphertext",
            row_key=f"{cid}|{seq}",
        )
        repo.insert_message(
            s,
            tenant_id=t,
            conversation_id=cid,
            seq=seq,
            role="customer",
            ciphertext=blob,
            key_id=kid,
            client_message_id=key,
        )
    w.turns.send_message(t, me, cid, key, "lost")


# ---------------- D. security / logging ----------------


def test_logs_and_audit_never_contain_message_text(
    tenants: dict[str, UUID],
    make_world: Any,
    superuser: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    w, me, t = make_world([plan(reply="answer-9921")]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    w.turns.send_message(t, me, row.id, uuid4(), CUSTOMER_TEXT)
    w.conversations.get(t, actor(READER), row.id, include_messages=True)
    logged = "\n".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    assert CUSTOMER_TEXT not in logged and "answer-9921" not in logged
    audit = json.dumps(
        [list(map(str, r)) for r in sql(superuser, "SELECT * FROM audit_events")]
    )
    assert CUSTOMER_TEXT not in audit and "answer-9921" not in audit


def test_runtime_role_cannot_rewrite_history(
    tenants: dict[str, UUID], make_world: Any, runtime: Engine
) -> None:
    w, me, t = make_world([plan()]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    w.turns.send_message(t, me, row.id, uuid4(), "hello")
    from app.database.tenant_context import set_tenant

    with Session(runtime) as s, s.begin():
        set_tenant(s, t)
        for stmt in (
            "UPDATE messages SET role = 'system' WHERE conversation_id = :c",
            "DELETE FROM messages WHERE conversation_id = :c",
        ):
            nested = s.begin_nested()
            with pytest.raises(Exception, match="permission|append-only|denied"):
                s.execute(text(stmt), {"c": row.id})
            nested.rollback()


# ---------------- race / defensive branches ----------------


def _failed_turn(w: World, t: UUID, me: Actor, cid: UUID, key: UUID) -> None:
    class Boom(FakeProvider):
        def complete(self, request: Any) -> Any:
            raise RuntimeError("provider bug")

    w.turns = TurnService(
        lambda: Session(w.runtime),
        w.turns._keys,  # pyright: ignore[reportPrivateUsage]
        Boom(),
        w.registry,
    )
    with pytest.raises(RuntimeError):
        w.turns.send_message(t, me, cid, key, "hello")


def test_live_in_progress_key_without_conversation_lease_is_refused(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    key = uuid4()
    _failed_turn(w, t, me, row.id, key)
    sql(
        superuser,
        "UPDATE idempotency_keys SET status = 'in_progress', "
        "lease_id = gen_random_uuid(), lease_until = now() + interval '1 hour' "
        "WHERE key = :k",
        k=key,
    )
    with pytest.raises(TurnInProgress):
        w.turns.send_message(t, me, row.id, key, "hello")
    assert conv_row(superuser, row.id).turn_lease_id is None  # lease wapas


def test_key_finished_by_another_worker_between_lookup_and_lock_replays(
    tenants: dict[str, UUID], make_world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.brain import repository as repo

    w, me, t = make_world([plan(reply="done once")]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    key = uuid4()
    w.turns.send_message(t, me, row.id, key, "hello")
    real = repo.fetch_idempotency
    seen = {"n": 0}

    def late(session: Any, tenant: UUID, k: UUID, *, lock: bool) -> Any:
        seen["n"] += 1
        return None if seen["n"] == 1 else real(session, tenant, k, lock=lock)

    monkeypatch.setattr(repo, "fetch_idempotency", late)
    again = w.turns.send_message(t, me, row.id, key, "hello")
    assert again.replayed and again.reply == "done once"
    assert len(w.provider.requests) == 1


def test_missing_stored_reply_is_reported_not_invented(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world([plan()]), actor(), tenants["a"]
    row = w.conversations.create(t, me)
    key = uuid4()
    w.turns.send_message(t, me, row.id, key, "hello")
    with superuser.begin() as conn:
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        conn.execute(
            text("DELETE FROM messages WHERE conversation_id = :c AND seq = 2"),
            {"c": row.id},
        )
    with pytest.raises(ConversationNotFound):
        w.turns.send_message(t, me, row.id, key, "hello")


def test_cleanup_failure_does_not_hide_the_original_error(
    tenants: dict[str, UUID], make_world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.brain import repository as repo

    w, me, t = make_world(), actor(), tenants["a"]
    row = w.conversations.create(t, me)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise OSError("db went away")

    class Boom(FakeProvider):
        def complete(self, request: Any) -> Any:
            monkeypatch.setattr(repo, "release_lease", broken)
            raise RuntimeError("provider bug")

    w.turns = TurnService(
        lambda: Session(w.runtime),
        w.turns._keys,  # pyright: ignore[reportPrivateUsage]
        Boom(),
        w.registry,
    )
    with pytest.raises(RuntimeError, match="provider bug"):
        w.turns.send_message(t, me, row.id, uuid4(), "hello")


def test_stage_changed_under_the_turn_is_rejected(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    holder: dict[str, UUID] = {}

    class Mover(FakeProvider):
        def complete(self, request: Any) -> Any:
            sql(
                superuser,
                "UPDATE conversations SET stage = 'follow_up' WHERE id = :c",
                c=holder["cid"],
            )
            return super().complete(request)

    w, me, t = make_world(), actor(), tenants["a"]
    w.turns = TurnService(
        lambda: Session(w.runtime),
        w.turns._keys,  # pyright: ignore[reportPrivateUsage]
        Mover([plan("ask_catalog", "x")]),
        w.registry,
    )
    row = w.conversations.create(t, me)
    holder["cid"] = row.id
    from app.brain.errors import InvalidTransition

    with pytest.raises(InvalidTransition):
        w.turns.send_message(t, me, row.id, uuid4(), "hello")
    state = conv_row(superuser, row.id)
    assert state.turn_lease_id is None and state.last_seq == 1  # kuch galat nahi likha
