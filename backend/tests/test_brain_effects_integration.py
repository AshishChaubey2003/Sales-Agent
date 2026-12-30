# ruff: noqa: E501
"""R5-E2: consent + lead capture, real Postgres par (app_runtime, forced RLS).

INTEGRATION_DB=1 chahiye; sirf sandbox/CI database. LLM hamesha FakeProvider (koi
network ya paid call nahi). Tx C ke andar effects ka atomic hona, har write par injected
failure se rollback, permission dobara jaanch, duplicate/concurrent capture, tenant
isolation aur "PII kahin leak nahi" yahan jaanchte hain.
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
from cryptography.exceptions import InvalidTag
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.brain import consent
from app.brain import effects as effects_mod
from app.brain import repository as repo
from app.brain.conversations import ConversationService, tenant_tx
from app.brain.effects import INVALID_DETAILS_REPLY, apply_effects
from app.brain.errors import IdempotencyMismatch
from app.brain.lifecycle import Actor
from app.brain.llm import FakeProvider
from app.brain.planning import HANDOFF_REPLY
from app.brain.state import Effect
from app.brain.tools.handlers import build_registry
from app.brain.turn import TurnService
from app.config import BootstrapSettings, Settings
from app.crypto import KeyProvider, blind_index, decrypt, load_key_provider
from app.database.session import build_database_url, build_runtime_database_url

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

SLUGS = "('p5e2-a', 'p5e2-b')"
CHAT = frozenset({"sales_brain.chat", "conversations.read", "business.read"})
FULL = CHAT | {"leads.capture"}
WIPE = (
    "lead_events", "leads", "consent_records", "handoff_events",
    "conversation_summaries", "messages", "idempotency_keys", "conversations",
    "audit_events",
)  # fmt: skip
EMAIL, PHONE, NAME = "ravi.kumar@example.com", "+919876543210", "Ravi Kumar"
CONTACT_TEXT = f"I am {NAME}, mail {EMAIL} or call +91 98765 43210"
PII = (EMAIL, "9876543210", "98765 43210", NAME, "Ravi")


def plan(
    intent: str = "express_interest", reply: str = "Sure!", calls: Any = None
) -> str:
    return json.dumps({"intent": intent, "reply": reply, "tool_calls": calls or []})


CAPTURE_CALL = [
    {
        "name": "capture_lead",
        "args": {"name": NAME, "email": EMAIL, "phone": "+91 98765 43210"},
    }
]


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
        pool_size=8,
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
                "INSERT INTO tenants (slug, name) VALUES ('p5e2-a', 'A'), ('p5e2-b', 'B') RETURNING slug, id"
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


class World:
    def __init__(self, runtime: Engine, keys: KeyProvider, script: list[Any]) -> None:
        self.runtime, self.keys = runtime, keys
        self.provider = FakeProvider(script)
        self.registry = build_registry(lambda: Session(runtime))
        self.conversations = ConversationService(lambda: Session(runtime), keys)
        self.turns = TurnService(
            lambda: Session(runtime), keys, self.provider, self.registry
        )

    def tx(self, tenant: UUID):
        return tenant_tx(lambda: Session(self.runtime), tenant)


@pytest.fixture
def make_world(runtime: Engine, keys: KeyProvider) -> Iterator[Any]:
    worlds: list[World] = []

    def build(script: list[Any] | None = None) -> World:
        world = World(runtime, keys, script or [])
        worlds.append(world)
        return world

    yield build
    for world in worlds:
        world.registry.close()
    assert runtime.pool.checkedout() == 0  # type: ignore[attr-defined]


def actor(perms: frozenset[str] = FULL) -> Actor:
    return Actor(user_id=uuid4(), permissions=perms)


def sql(superuser: Engine, query: str, **params: Any) -> list[Any]:
    with superuser.begin() as conn:
        result = conn.execute(text(query), params)
        return list(result.all()) if result.returns_rows else []


def n(superuser: Engine, table: str, tenant: UUID) -> int:
    return sql(
        superuser, f"SELECT count(*) FROM {table} WHERE tenant_id = :t", t=tenant
    )[0][0]  # noqa: S608


def say(
    w: World, t: UUID, me: Actor, cid: UUID, content: str, key: UUID | None = None
) -> Any:
    return w.turns.send_message(t, me, cid, key or uuid4(), content)


def lead_capture_conv(w: World, superuser: Engine, t: UUID, me: Actor) -> UUID:
    cid = w.conversations.create(t, me).id
    sql(
        superuser,
        "UPDATE conversations SET stage = 'lead_capture' WHERE id = :c",
        c=cid,
    )
    return cid


def prompted(
    w: World, superuser: Engine, t: UUID, me: Actor, extra: list[Any] | None = None
):
    """lead_capture conversation + consent prompt de chuki. (cid, prompt_outcome)"""
    w.provider._script.insert(0, plan())  # type: ignore[attr-defined]
    cid = lead_capture_conv(w, superuser, t, me)
    return cid, say(w, t, me, cid, "I want the oak chair")


def evidence_of(w: World, superuser: Engine, t: UUID, consent_id: UUID) -> str:
    row = sql(
        superuser,
        "SELECT evidence_ciphertext, evidence_key_id FROM consent_records WHERE id = :i",
        i=consent_id,
    )[0]
    return decrypt(
        w.keys,
        bytes(row[0]),
        row[1],
        tenant_id=t,
        table="consent_records",
        column="evidence",
        row_key=consent_id,
    ).decode()


def grant_via_flow(
    w: World, superuser: Engine, t: UUID, me: Actor, answer: str = "Haan ji"
) -> tuple[UUID, Any]:
    cid, first = prompted(w, superuser, t, me)
    second = say(w, t, me, cid, answer)
    return cid, (first, second)


def audit_actions(superuser: Engine, t: UUID) -> list[str]:
    return [
        r[0]
        for r in sql(
            superuser,
            "SELECT action FROM audit_events WHERE tenant_id = :t ORDER BY id",
            t=t,
        )
    ]


# ---------------- 1. golden path -----------------------------------------------
def test_prompt_grant_capture_end_to_end(
    tenants: dict[str, UUID],
    make_world: Any,
    superuser: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    w, me, t = (
        make_world(
            [
                plan(),
                plan("share_details", "Saving details", CAPTURE_CALL),
                plan("other", f"Saved {EMAIL} and {PHONE}!"),
            ]
        ),
        actor(),
        tenants["a"],
    )
    cid = lead_capture_conv(w, superuser, t, me)

    first = say(w, t, me, cid, "I want the oak chair")
    assert first.reply == consent.CONSENT_TEXT and first.stage == "lead_capture"
    meta = sql(
        superuser,
        "SELECT meta FROM messages WHERE conversation_id = :c AND seq = :s",
        c=cid,
        s=first.assistant_seq,
    )[0][0]
    assert (
        meta["consent_prompt"] == "lead_capture.v1"
        and meta["consent_prompt_seq"] == first.assistant_seq
    )
    calls_before = len(w.provider.requests)

    second = say(w, t, me, cid, "Haan ji")
    assert (
        len(w.provider.requests) == calls_before
    )  # consent turn par LLM chala hi nahi
    assert second.reply == consent.GRANT_REPLY and second.stage == "follow_up"
    (grant,) = sql(
        superuser,
        "SELECT id, action, purpose, channel, consent_text_version, consent_text_hash, prompt_seq, evidence_seq, actor_user_id FROM consent_records WHERE tenant_id = :t",
        t=t,
    )
    assert (
        grant.action == "granted"
        and grant.purpose == "lead_capture"
        and grant.channel == "internal"
    )
    assert (
        grant.consent_text_version == "lead_capture.v1"
        and grant.consent_text_hash == consent.CONSENT_HASH
    )
    assert (
        grant.prompt_seq == first.assistant_seq
        and grant.evidence_seq == second.customer_seq == grant.prompt_seq + 1
    )
    assert evidence_of(w, superuser, t, grant.id) == "Haan ji"
    assert n(superuser, "leads", t) == 0  # abhi sirf consent: contact ab tak nahi aaya

    third = say(w, t, me, cid, CONTACT_TEXT)
    assert third.reply == consent.CAPTURED_REPLY and third.stage == "follow_up"
    assert not any(p.lower() in third.reply.lower() for p in PII)

    (lead,) = sql(superuser, "SELECT * FROM leads WHERE tenant_id = :t", t=t)
    assert lead.origin_conversation_id == cid and lead.consent_record_id == grant.id
    assert (
        lead.key_id == "d1" and lead.blind_index_key_id == "i1" and lead.status == "new"
    )

    def open_(blob: Any, column: str) -> str:
        return decrypt(
            w.keys,
            bytes(blob),
            lead.key_id,
            tenant_id=t,
            table="leads",
            column=column,
            row_key=lead.id,
        ).decode()

    assert open_(lead.name_ciphertext, "name_ciphertext") == NAME
    assert open_(lead.email_ciphertext, "email_ciphertext") == EMAIL
    assert open_(lead.phone_ciphertext, "phone_ciphertext") == PHONE
    assert bytes(lead.email_blind_index) == blind_index(w.keys, EMAIL, tenant_id=t)[0]
    assert bytes(lead.phone_blind_index) == blind_index(w.keys, PHONE, tenant_id=t)[0]
    with pytest.raises(InvalidTag):  # galat column ka AAD
        decrypt(
            w.keys,
            bytes(lead.name_ciphertext),
            lead.key_id,
            tenant_id=t,
            table="leads",
            column="email_ciphertext",
            row_key=lead.id,
        )

    events = sql(
        superuser,
        "SELECT event_type, actor_type, detail FROM lead_events WHERE lead_id = :l",
        l=lead.id,
    )
    assert [e.event_type for e in events] == ["created"] and events[
        0
    ].actor_type == "system"
    actions = audit_actions(superuser, t)
    assert "consent.record" in actions and "lead.create" in actions

    # PII kahin nahi: na audit/meta/events, na logs, na LLM ki agli window
    blob = json.dumps(
        sql(superuser, "SELECT detail FROM audit_events WHERE tenant_id = :t", t=t),
        default=str,
    )
    blob += json.dumps(
        sql(superuser, "SELECT meta FROM messages WHERE tenant_id = :t", t=t),
        default=str,
    )
    blob += json.dumps([dict(e._mapping) for e in events], default=str)
    for secret in (*PII, "Haan ji"):
        assert secret not in blob and secret not in caplog.text
    w.provider._script.append(plan("other", "Anything else?"))  # type: ignore[attr-defined]
    say(w, t, me, cid, "thanks")
    sent = json.dumps(
        [[m.content for m in r.messages] for r in w.provider.requests[-1:]]
    )
    assert EMAIL not in sent and "98765" not in sent


def test_evidence_survives_message_purge_and_is_bound_to_its_row(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, _ = grant_via_flow(w, superuser, t, me, "Bilkul!")
    (gid,) = [
        r[0]
        for r in sql(
            superuser, "SELECT id FROM consent_records WHERE tenant_id = :t", t=t
        )
    ]
    with superuser.begin() as conn:  # conversation purge ki tarah: messages gaye
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        conn.exec_driver_sql("DELETE FROM messages WHERE conversation_id = %s", (cid,))
    assert evidence_of(w, superuser, t, gid) == "Bilkul!"
    row = sql(
        superuser,
        "SELECT evidence_ciphertext, evidence_key_id FROM consent_records WHERE id = :i",
        i=gid,
    )[0]
    for bad in (
        {"row_key": uuid4()},
        {"column": "evidence_ciphertext"},
        {"tenant_id": tenants["b"]},
    ):
        args = {
            "tenant_id": t,
            "table": "consent_records",
            "column": "evidence",
            "row_key": gid,
            **bad,
        }
        with pytest.raises(InvalidTag):
            decrypt(w.keys, bytes(row[0]), row[1], **args)


# ---------------- 2. deterministic consent, LLM cannot grant --------------------------
def test_llm_labels_never_grant_consent(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world([plan("give_consent", "consent given!")]),
        actor(),
        tenants["a"],
    )
    cid = lead_capture_conv(w, superuser, t, me)  # koi prompt hai hi nahi
    out = say(w, t, me, cid, "yes please record my consent")
    assert out.reply == consent.CONSENT_TEXT  # LLM ka text nahi, fixed prompt
    assert n(superuser, "consent_records", t) == 0 and n(superuser, "leads", t) == 0


def test_llm_cannot_request_record_consent_tool(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    call = [
        {
            "name": "record_consent",
            "args": {"prompt_seq": 1, "evidence_seq": 2, "evidence": "yes"},
        }
    ]
    w, me, t = (
        make_world([plan("give_consent", "ok", call), plan("other", "done")]),
        actor(),
        tenants["a"],
    )
    cid = lead_capture_conv(w, superuser, t, me)
    say(w, t, me, cid, "hello")
    assert n(superuser, "consent_records", t) == 0


def test_ambiguous_then_ambiguous_is_negative_and_llm_is_not_asked(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, first = prompted(w, superuser, t, me)
    seen = len(w.provider.requests)
    one = say(w, t, me, cid, "maybe later?")
    assert one.reply == consent.CLARIFY_REPLY and one.stage == "lead_capture"
    two = say(w, t, me, cid, "hmm")
    assert two.reply == consent.DECLINE_REPLY and two.stage == "follow_up"
    assert len(w.provider.requests) == seen and n(superuser, "consent_records", t) == 0
    ambig = [
        r[0].get("ambig")
        for r in sql(
            superuser,
            "SELECT meta FROM messages WHERE conversation_id = :c AND role = 'assistant' ORDER BY seq",
            c=cid,
        )
    ]
    assert ambig == [0, 1, None]  # prompt, clarification, decline


def test_clarification_then_clear_yes_is_granted_with_the_new_prompt_seq(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, _ = prompted(w, superuser, t, me)
    clar = say(w, t, me, cid, "what for")
    yes = say(w, t, me, cid, "yes")
    assert yes.reply == consent.GRANT_REPLY
    (g,) = sql(
        superuser,
        "SELECT prompt_seq, evidence_seq FROM consent_records WHERE tenant_id = :t",
        t=t,
    )
    assert (
        g.prompt_seq == clar.assistant_seq
        and g.evidence_seq == yes.customer_seq == clar.assistant_seq + 1
    )


@pytest.mark.parametrize(
    "answer", ["no thanks", "nahi", "stop", "yes but no", "mat lena"]
)
def test_negative_answers_record_nothing_and_a_new_request_asks_again(
    answer: str, tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, _ = prompted(w, superuser, t, me)
    out = say(w, t, me, cid, answer)
    assert out.reply == consent.DECLINE_REPLY and out.stage == "follow_up"
    assert n(superuser, "consent_records", t) == 0
    w.provider._script.extend([plan("share_details", "ok")])  # type: ignore[attr-defined]
    again = say(w, t, me, cid, "actually here are my details")
    assert again.reply == consent.CONSENT_TEXT  # nayi peshkash; purani 'no' grant nahi


# ---------------- 3. permissions -----------------------------------------------------
def test_missing_permission_gives_safe_reply_no_prompt_and_denied_audit(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world([plan("express_interest", f"send me {EMAIL}")]),
        actor(CHAT),
        tenants["a"],
    )
    cid = lead_capture_conv(w, superuser, t, me)
    out = say(w, t, me, cid, "I want it")
    assert out.reply == consent.NO_CAPTURE_REPLY and EMAIL not in out.reply
    assert n(superuser, "consent_records", t) == 0 and n(superuser, "leads", t) == 0
    (row,) = sql(
        superuser,
        "SELECT outcome, resource_type, detail FROM audit_events WHERE tenant_id = :t AND action = 'lead.capture_denied'",
        t=t,
    )
    assert row.outcome == "denied" and row.detail == {"reason": "missing_permission"}
    meta = sql(
        superuser,
        "SELECT meta FROM messages WHERE conversation_id = :c AND role = 'assistant'",
        c=cid,
    )[0][0]
    assert "consent_prompt" not in meta


def test_permission_lost_between_prompt_and_answer_grants_nothing(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, owner, t = make_world(), actor(), tenants["a"]
    cid, _ = prompted(w, superuser, t, owner)
    weaker = Actor(user_id=owner.user_id, permissions=CHAT)
    out = say(w, t, weaker, cid, "yes")
    assert out.reply == consent.NO_CAPTURE_REPLY
    assert n(superuser, "consent_records", t) == 0
    assert "lead.capture_denied" in audit_actions(superuser, t)


def test_llm_capture_tool_is_refused_by_registry_without_permission(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world([plan("share_details", "ok", CAPTURE_CALL), plan("other", "done")]),
        actor(CHAT),
        tenants["a"],
    )
    cid = w.conversations.create(t, me).id
    sql(superuser, "UPDATE conversations SET stage = 'follow_up' WHERE id = :c", c=cid)
    out = say(w, t, me, cid, CONTACT_TEXT)
    assert n(superuser, "leads", t) == 0 and out.reply == consent.NO_CAPTURE_REPLY


def _prime_adjacent(
    w: World, superuser: Engine, t: UUID, me: Actor
) -> tuple[UUID, int, int]:
    """Prompt + uske turant baad customer message ('maybe': grant nahi). (cid, prompt, evidence)"""
    cid, first = prompted(w, superuser, t, me)
    second = say(w, t, me, cid, "maybe")
    return cid, first.assistant_seq, second.customer_seq


def _consent_effect(prompt: int, evidence: int, text_: str = "yes") -> Effect:
    return Effect(
        tool="record_consent",
        args={"prompt_seq": prompt, "evidence_seq": evidence, "evidence": text_},
    )


def _capture_effect(**over: Any) -> Effect:
    return Effect(
        tool="capture_lead",
        args={"name": NAME, "email": EMAIL, "phone": "+91 98765 43210", **over},
    )


def run_effects(
    w: World, t: UUID, cid: UUID, me: Actor, effects: tuple[Effect, ...], seq: int = 50
) -> Any:
    with w.tx(t) as session:
        return apply_effects(
            session,
            keys=w.keys,
            tenant_id=t,
            conversation_id=cid,
            actor=me,
            effects=effects,
            message_seq=seq,
            request_id="req-1",
        )


def test_effects_recheck_permission_inside_tx_c(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    weak = Actor(
        user_id=me.user_id, permissions=CHAT
    )  # registry paar kar gaya maan lo; yahan rokna hai
    out = run_effects(w, t, cid, weak, (_consent_effect(p, e), _capture_effect()))
    assert out.denied and out.reply == consent.NO_CAPTURE_REPLY
    assert n(superuser, "consent_records", t) == 0 and n(superuser, "leads", t) == 0
    assert audit_actions(superuser, t).count("lead.capture_denied") == 2


def test_consent_effect_needs_a_real_prompt_and_adjacent_customer_message(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    for prompt, evidence in (
        (p, e + 1),
        (p + 1, e + 1),
        (99, 100),
        (e, e + 1),
    ):  # galat jodi
        out = run_effects(w, t, cid, me, (_consent_effect(prompt, evidence),))
        assert out.denied and out.consent_id is None
    assert n(superuser, "consent_records", t) == 0
    ok = run_effects(w, t, cid, me, (_consent_effect(p, e),))
    assert ok.consent_id is not None and n(superuser, "consent_records", t) == 1


def test_consent_effect_is_idempotent_and_reuses_the_live_grant(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    one = run_effects(w, t, cid, me, (_consent_effect(p, e),))
    two = run_effects(w, t, cid, me, (_consent_effect(p, e),))
    assert one.consent_id == two.consent_id and n(superuser, "consent_records", t) == 1


# ---------------- 4. capture preconditions ---------------------------------------------
def test_capture_without_consent_stores_nothing(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, _, _ = _prime_adjacent(w, superuser, t, me)
    out = run_effects(w, t, cid, me, (_capture_effect(),))
    assert out.denied and out.reply == consent.NO_CONSENT_REPLY and not out.captured
    assert n(superuser, "leads", t) == 0
    assert "lead.capture_denied" in audit_actions(superuser, t)


def _insert_consent(
    superuser: Engine,
    t: UUID,
    cid: UUID,
    *,
    action: str = "granted",
    version: str = "lead_capture.v1",
    text_hash: str | None = None,
    revokes: UUID | None = None,
) -> UUID:
    cid_row = uuid4()
    sql(
        superuser,
        "INSERT INTO consent_records (id, tenant_id, conversation_id, purpose, action, channel, consent_text_version, consent_text_hash, prompt_seq, evidence_seq, evidence_ciphertext, evidence_key_id, revokes_consent_record_id) "
        "VALUES (:i, :t, :c, 'lead_capture', :a, 'chat', :v, :h, 1, 2, :e, 'd1', :r)",
        i=cid_row, t=t, c=cid, a=action, v=version, h=text_hash or consent.CONSENT_HASH, e=b"x" * 40, r=revokes,
    )  # fmt: skip
    return cid_row


def test_revoked_wrong_wording_and_foreign_grants_do_not_authorize_capture(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid1 = w.conversations.create(t, me).id
    cid2 = w.conversations.create(t, me).id
    cid3 = w.conversations.create(t, me).id
    g = _insert_consent(superuser, t, cid1)
    _insert_consent(superuser, t, cid1, action="revoked", revokes=g)  # revoked
    _insert_consent(superuser, t, cid2, text_hash="0" * 64)  # wording badla
    _insert_consent(superuser, t, uuid4())  # kisi aur conversation ka grant
    for cid in (cid1, cid2, cid3):
        out = run_effects(w, t, cid, me, (_capture_effect(),))
        assert out.denied and not out.captured
    assert n(superuser, "leads", t) == 0


@pytest.mark.parametrize(
    "over",
    [{"email": "not-an-email"}, {"phone": "12"}, {"name": ""}, {"name": "x" * 150}],
)
def test_invalid_contact_details_are_not_stored(
    over: dict[str, str], tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    out = run_effects(w, t, cid, me, (_consent_effect(p, e), _capture_effect(**over)))
    assert out.reply == INVALID_DETAILS_REPLY and not out.captured
    assert n(superuser, "leads", t) == 0


def test_handoff_runs_first_and_wins_the_reply(
    tenants: dict[str, UUID],
    make_world: Any,
    superuser: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    order: list[str] = []
    for name in ("insert_handoff", "insert_consent", "insert_lead"):
        original = getattr(repo, name)
        monkeypatch.setattr(
            repo,
            name,
            lambda *a, _o=original, _n=name, **k: (order.append(_n), _o(*a, **k))[1],
        )
    handoff = Effect(tool="request_human_handoff", args={"reason": "customer_request"})
    out = run_effects(
        w, t, cid, me, (_capture_effect(), _consent_effect(p, e), handoff), seq=77
    )
    assert order == ["insert_handoff", "insert_consent", "insert_lead"]
    assert out.reply == HANDOFF_REPLY and out.captured
    (h,) = sql(
        superuser,
        "SELECT reason, message_seq FROM handoff_events WHERE tenant_id = :t",
        t=t,
    )
    assert h.reason == "customer_request" and h.message_seq == 77


def test_handoff_effect_needs_chat_permission(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid = w.conversations.create(t, me).id
    handoff = Effect(tool="request_human_handoff", args={})
    with pytest.raises(PermissionError):
        run_effects(
            w,
            t,
            cid,
            Actor(user_id=me.user_id, permissions=frozenset({"leads.capture"})),
            (handoff,),
        )
    assert n(superuser, "handoff_events", t) == 0


def test_llm_handoff_request_moves_conversation_to_human(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    call = [{"name": "request_human_handoff", "args": {}}]
    w, me, t = (
        make_world(
            [
                plan("express_interest", "one moment", call),
                plan("express_interest", "connecting you"),
            ]
        ),
        actor(),
        tenants["a"],
    )
    cid = w.conversations.create(t, me).id
    out = say(w, t, me, cid, "let me talk to a person")
    assert out.reply == HANDOFF_REPLY and out.stage == "human_handoff"
    row = sql(
        superuser, "SELECT status, stage FROM conversations WHERE id = :c", c=cid
    )[0]
    assert (row.status, row.stage) == ("handed_off", "human_handoff")
    reasons = sql(
        superuser, "SELECT reason FROM handoff_events WHERE tenant_id = :t", t=t
    )
    assert [r[0] for r in reasons] == ["customer_request"]


def test_intent_driven_handoff_also_writes_a_handoff_event(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world([plan("ask_human", "sure, a colleague will help")]),
        actor(),
        tenants["a"],
    )
    cid = w.conversations.create(t, me).id
    out = say(w, t, me, cid, "I want a human")
    assert out.stage == "human_handoff" and out.reply == "sure, a colleague will help"
    rows = sql(
        superuser,
        "SELECT reason, message_seq FROM handoff_events WHERE tenant_id = :t",
        t=t,
    )
    assert [(r.reason, r.message_seq) for r in rows] == [
        ("customer_request", out.assistant_seq)
    ]


# ---------------- 5. duplicates and idempotency -----------------------------------------------
def test_duplicate_capture_is_already_captured_never_a_second_lead_or_500(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    first = run_effects(w, t, cid, me, (_consent_effect(p, e), _capture_effect()))
    assert first.captured and not first.already_captured
    again = run_effects(w, t, cid, me, (_capture_effect(email="other@example.com"),))
    assert (
        again.already_captured
        and not again.captured
        and again.reply == consent.ALREADY_CAPTURED_REPLY
    )
    assert again.lead_id == first.lead_id
    assert n(superuser, "leads", t) == 1 and n(superuser, "lead_events", t) == 1
    assert audit_actions(superuser, t).count("lead.create") == 1


def test_customer_resends_contact_after_capture_gets_safe_reply(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world(
            [
                plan(),
                plan("share_details", "ok", CAPTURE_CALL),
                plan("other", "x"),
                plan("share_details", "again", CAPTURE_CALL),
                plan("other", "y"),
            ]
        ),
        actor(),
        tenants["a"],
    )
    cid = lead_capture_conv(w, superuser, t, me)
    say(w, t, me, cid, "I want it")
    say(w, t, me, cid, "yes")
    say(w, t, me, cid, CONTACT_TEXT)
    out = say(w, t, me, cid, CONTACT_TEXT + " again")
    assert out.reply == consent.ALREADY_CAPTURED_REPLY and n(superuser, "leads", t) == 1


def test_same_key_same_content_replays_and_different_content_is_rejected(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world(
            [plan(), plan("share_details", "ok", CAPTURE_CALL), plan("other", "x")]
        ),
        actor(),
        tenants["a"],
    )
    cid = lead_capture_conv(w, superuser, t, me)
    say(w, t, me, cid, "I want it")
    say(w, t, me, cid, "yes")
    key = uuid4()
    first = say(w, t, me, cid, CONTACT_TEXT, key)
    snapshot = (
        n(superuser, "leads", t),
        n(superuser, "consent_records", t),
        n(superuser, "lead_events", t),
        n(superuser, "audit_events", t),
        n(superuser, "messages", t),
    )
    calls = len(w.provider.requests)
    again = say(w, t, me, cid, CONTACT_TEXT, key)
    assert again.replayed and again.reply == first.reply == consent.CAPTURED_REPLY
    assert len(w.provider.requests) == calls  # LLM dobara nahi
    assert snapshot == (
        n(superuser, "leads", t),
        n(superuser, "consent_records", t),
        n(superuser, "lead_events", t),
        n(superuser, "audit_events", t),
        n(superuser, "messages", t),
    )
    with pytest.raises(IdempotencyMismatch):
        say(w, t, me, cid, "different content", key)


def test_consent_turn_replay_does_not_grant_twice(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, _ = prompted(w, superuser, t, me)
    key = uuid4()
    say(w, t, me, cid, "yes", key)
    again = say(w, t, me, cid, "yes", key)
    assert again.replayed and n(superuser, "consent_records", t) == 1


def test_concurrent_duplicate_capture_creates_exactly_one_lead(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    run_effects(w, t, cid, me, (_consent_effect(p, e),))
    barrier, results, errors = threading.Barrier(4), [], []

    def worker(i: int) -> None:
        try:
            barrier.wait(timeout=10)
            results.append(
                run_effects(
                    w, t, cid, me, (_capture_effect(email=f"u{i}@example.com"),)
                )
            )
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=30)
    assert not errors
    assert (
        sum(r.captured for r in results) == 1
        and sum(r.already_captured for r in results) == 3
    )
    assert n(superuser, "leads", t) == 1 and n(superuser, "lead_events", t) == 1
    assert audit_actions(superuser, t).count("lead.create") == 1


# ---------------- 6. atomicity: every write stage rolls everything back -------------------------
def _counts(superuser: Engine, t: UUID) -> dict[str, int]:
    return {
        "consent": n(superuser, "consent_records", t),
        "leads": n(superuser, "leads", t),
        "events": n(superuser, "lead_events", t),
        "audit_create": sql(
            superuser,
            "SELECT count(*) FROM audit_events WHERE tenant_id = :t AND action IN ('lead.create', 'consent.record')",
            t=t,
        )[0][0],
    }


def test_successful_capture_writes_all_four_records_together(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    run_effects(w, t, cid, me, (_consent_effect(p, e), _capture_effect()))
    assert _counts(superuser, t) == {
        "consent": 1,
        "leads": 1,
        "events": 1,
        "audit_create": 2,
    }


@pytest.mark.parametrize(
    "stage",
    [
        "insert_consent",
        "insert_lead",
        "insert_lead_event",
        "audit_consent",
        "audit_lead",
    ],
)
def test_failure_at_any_write_rolls_back_the_whole_capture(
    stage: str,
    tenants: dict[str, UUID],
    make_world: Any,
    superuser: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w, me, t = make_world(), actor(), tenants["a"]
    cid, p, e = _prime_adjacent(w, superuser, t, me)
    before = _counts(superuser, t)

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("injected")

    if stage.startswith("insert"):
        monkeypatch.setattr(repo, stage, boom)
    else:
        wanted = "consent.record" if stage == "audit_consent" else "lead.create"
        real = effects_mod.record_audit_event

        def audit(session: Any, **kw: Any) -> None:
            if kw["action"] == wanted:
                raise RuntimeError("injected")
            real(session, **kw)

        monkeypatch.setattr(effects_mod, "record_audit_event", audit)
    with pytest.raises(RuntimeError, match="injected"):
        run_effects(w, t, cid, me, (_consent_effect(p, e), _capture_effect()))
    assert (
        _counts(superuser, t)
        == before
        == {"consent": 0, "leads": 0, "events": 0, "audit_create": 0}
    )


def test_failed_turn_leaves_nothing_and_a_retry_completes_exactly_once(
    tenants: dict[str, UUID],
    make_world: Any,
    superuser: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w, me, t = (
        make_world(
            [
                plan(),
                plan("share_details", "ok", CAPTURE_CALL),
                plan("other", "x"),
                plan("share_details", "ok", CAPTURE_CALL),
                plan("other", "x"),
            ]
        ),
        actor(),
        tenants["a"],
    )
    cid = lead_capture_conv(w, superuser, t, me)
    say(w, t, me, cid, "I want it")
    say(w, t, me, cid, "yes")
    key = uuid4()
    original = repo.insert_lead_event
    monkeypatch.setattr(
        repo,
        "insert_lead_event",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("injected")),
    )
    messages_before = n(superuser, "messages", t)
    with pytest.raises(RuntimeError, match="injected"):
        say(w, t, me, cid, CONTACT_TEXT, key)
    assert n(superuser, "leads", t) == 0 and n(superuser, "lead_events", t) == 0
    status = sql(
        superuser, "SELECT status FROM idempotency_keys WHERE key = :k", k=key
    )[0][0]
    assert status == "failed"
    assert (
        n(superuser, "messages", t) == messages_before + 1
    )  # sirf customer message (Tx A)
    assert (
        sql(superuser, "SELECT turn_lease_id FROM conversations WHERE id = :c", c=cid)[
            0
        ][0]
        is None
    )
    monkeypatch.setattr(repo, "insert_lead_event", original)
    out = say(w, t, me, cid, CONTACT_TEXT, key)
    assert out.reply == consent.CAPTURED_REPLY and not out.replayed
    assert (n(superuser, "leads", t), n(superuser, "lead_events", t)) == (1, 1)
    assert n(superuser, "messages", t) == messages_before + 2  # customer ek hi baar


# ---------------- 7. tenant isolation / RLS ------------------------------------------------------
def test_tenant_b_cannot_see_use_or_forge_tenant_a_data(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine, runtime: Engine
) -> None:
    w, me, a, b = make_world(), actor(), tenants["a"], tenants["b"]
    cid, _ = grant_via_flow(w, superuser, a, me)
    run_effects(w, a, cid, me, (_capture_effect(),))
    assert n(superuser, "leads", a) == 1

    with w.tx(b) as session:  # tenant B ka session A ki rows nahi dekhta
        for table in (
            "leads",
            "consent_records",
            "lead_events",
            "messages",
        ):
            assert (
                session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
            )  # noqa: S608
    # A ki conversation par B ke naam se effects: na grant, na lead
    out = run_effects(w, b, cid, actor(), (_consent_effect(2, 3), _capture_effect()))
    assert out.denied and not out.captured
    assert (n(superuser, "leads", b), n(superuser, "consent_records", b)) == (0, 0)
    assert n(superuser, "leads", a) == 1
    with (
        Session(runtime) as session,
        session.begin(),
    ):  # tenant set hi nahi: kuch nahi dikhta
        assert session.execute(text("SELECT count(*) FROM leads")).scalar_one() == 0
        assert (
            session.execute(text("SELECT count(*) FROM consent_records")).scalar_one()
            == 0
        )


def test_rls_rejects_a_lead_written_for_another_tenant(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine, runtime: Engine
) -> None:
    w, me, a, b = make_world(), actor(), tenants["a"], tenants["b"]
    cid = w.conversations.create(a, me).id
    with pytest.raises(DBAPIError), w.tx(a) as session:  # tenant A set, row B ki
        repo.insert_consent(
            session, tenant_id=b, consent_id=uuid4(), conversation_id=cid, channel="chat",
            version="lead_capture.v1", text_hash=consent.CONSENT_HASH, prompt_seq=1, evidence_seq=2,
            evidence_ciphertext=b"x" * 40, evidence_key_id="d1", actor_user_id=me.user_id,
        )  # fmt: skip
    assert n(superuser, "consent_records", b) == 0


def test_two_tenants_capture_independently_with_different_blind_indexes(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w = make_world()
    for slug in ("a", "b"):
        me, t = actor(), tenants[slug]
        cid, p, e = _prime_adjacent(w, superuser, t, me)
        run_effects(w, t, cid, me, (_consent_effect(p, e), _capture_effect()))
    rows = sql(
        superuser, "SELECT tenant_id, email_blind_index FROM leads ORDER BY tenant_id"
    )
    assert len(rows) == 2 and bytes(rows[0].email_blind_index) != bytes(
        rows[1].email_blind_index
    )
