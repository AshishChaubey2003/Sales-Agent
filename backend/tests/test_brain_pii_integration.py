# ruff: noqa: E501, F401, F811
"""R5-E2 privacy hardening: LLM ko jaane wali history me PII (real Postgres).

Mukhya guarantee: jis customer message se lead capture hua, uska text (naam, email,
phone) baad ke kisi LLM request me nahi jaata. Naam ki heuristic safai uske upar ki
extra parat hai. Current turn ka message LLM ko poora milta hai (details nikalne ke
liye) -- ye test me bhi saaf likha hai. LLM sirf FakeProvider hai (koi network nahi).
"""

import json
import logging
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine

from app.brain import consent
from app.brain import repository as repo
from app.brain.lifecycle import Actor
from app.brain.redaction import CONTACT_PLACEHOLDER, PII_SEQ_KEY
from app.brain.turn import TurnService
from tests.test_brain_effects_integration import (  # fixtures + helpers
    CAPTURE_CALL,
    CHAT,
    CONTACT_TEXT,
    EMAIL,
    FULL,
    NAME,
    PII,
    World,
    actor,
    audit_actions,
    keys,
    lead_capture_conv,
    make_world,
    n,
    plan,
    runtime,
    say,
    sql,
    superuser,
    tenants,
)

SECRETS = (EMAIL, "ravi.kumar", "98765", "9876543210", "Ravi", "Kumar")


def texts(request: Any) -> list[str]:
    return [m.content for m in request.messages]


def history_of(request: Any) -> list[str]:
    """Request ke saare messages: system prompt aur aakhri (current) customer message chhod kar."""
    msgs = [m for m in request.messages if m.role != "system"]
    last_user = max(i for i, m in enumerate(msgs) if m.role == "user")
    return [m.content for i, m in enumerate(msgs) if i != last_user]


def captured_world(
    make_world: Any, superuser: Engine, tenants: dict[str, UUID], extra: int = 3
):
    """greeting -> prompt -> 'Haan ji' -> contact (capture) -> `extra` aur turns."""
    script = [
        plan(),
        plan("share_details", "Saving", CAPTURE_CALL),
        plan("other", "done"),
    ] + [plan("other", f"reply {i}") for i in range(extra)]
    w, me, t = make_world(script), actor(), tenants["a"]
    cid = lead_capture_conv(w, superuser, t, me)
    say(w, t, me, cid, "I want the oak chair")
    say(w, t, me, cid, "Haan ji")
    before = len(w.provider.requests)
    captured = say(w, t, me, cid, CONTACT_TEXT)
    return w, me, t, cid, captured, before


# ---------------- primary guarantee: captured plaintext kabhi LLM history me nahi -------------
def test_captured_message_never_reaches_later_llm_requests(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t, cid, captured, before = captured_world(make_world, superuser, tenants)
    assert captured.reply == consent.CAPTURED_REPLY
    capture_turn = w.provider.requests[before:]
    # current turn: LLM ko details milti hain (tool args banane ke liye): yahi ek jagah
    assert any(EMAIL in texts(r)[-1] for r in capture_turn[:1])
    for text_ in ("What about delivery?", "ok", "one more thing, Ravi again"):
        mark = len(w.provider.requests)
        say(w, t, me, cid, text_)
        for request in w.provider.requests[mark:]:
            joined = "\n".join(history_of(request))
            for secret in SECRETS:
                assert secret not in joined, (secret, joined)
            assert CONTACT_PLACEHOLDER in joined
            assert "oak chair" in joined  # baatcheet ka matlab bacha hai
            assert "Haan ji" in joined  # consent ka jawab bhi samajh aata hai


def test_tool_results_and_second_round_context_hold_no_contact_details(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t, cid, captured, before = captured_world(make_world, superuser, tenants, 0)
    first, second = w.provider.requests[before : before + 2]
    tool_results = [
        m.content for m in second.messages if m.content.startswith("TOOL RESULTS")
    ]
    assert len(tool_results) == 1
    for secret in (EMAIL, "98765", "Ravi", "Kumar"):
        assert secret not in tool_results[0]
    # LLM ke apne plan ka echo isi turn me wapas jaata hai (usi ka banaya hua): sirf yahi turn
    assert not any(EMAIL in m for m in history_of(first))


def test_capture_turn_writes_only_an_integer_marker_to_message_meta(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t, cid, captured, _ = captured_world(make_world, superuser, tenants, 0)
    rows = sql(
        superuser,
        "SELECT seq, role, meta FROM messages WHERE conversation_id = :c ORDER BY seq",
        c=cid,
    )
    marked = [r for r in rows if r.meta and PII_SEQ_KEY in r.meta]
    assert [(r.seq, r.role) for r in marked] == [(captured.assistant_seq, "assistant")]
    assert marked[0].meta[PII_SEQ_KEY] == captured.customer_seq
    blob = json.dumps([r.meta for r in rows], default=str)
    assert not any(s in blob for s in (*PII, "Haan"))


def test_replaying_the_capture_turn_does_not_call_llm_or_expose_details(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t, cid, _, _ = captured_world(make_world, superuser, tenants, 0)
    key = uuid4()
    w.provider._script.extend(
        [plan("share_details", "Saving", CAPTURE_CALL), plan("other", "again")]
    )  # type: ignore[attr-defined]
    first = say(w, t, me, cid, CONTACT_TEXT + " (again)", key)
    assert first.reply == consent.ALREADY_CAPTURED_REPLY
    mark = len(w.provider.requests)
    replay = say(w, t, me, cid, CONTACT_TEXT + " (again)", key)
    assert replay.replayed and replay.reply == first.reply
    assert len(w.provider.requests) == mark  # replay me LLM nahi
    assert n(superuser, "leads", t) == 1
    # dusra (already_captured) message bhi marker se history se hat jaata hai
    w.provider._script.append(plan("other", "later"))  # type: ignore[attr-defined]
    say(w, t, me, cid, "thanks")
    joined = "\n".join(history_of(w.provider.requests[-1]))
    assert joined.count(CONTACT_PLACEHOLDER) == 2
    assert not any(s in joined for s in SECRETS)


def test_history_window_after_capture_in_a_small_window_still_clean(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine, runtime: Engine
) -> None:
    w, me, t, cid, _, _ = captured_world(make_world, superuser, tenants, 2)
    small = TurnService(
        w.turns._factory,
        w.keys,
        w.provider,
        w.registry,
        window_messages=4,  # type: ignore[attr-defined]
    )
    w.provider._script.append(plan("other", "w"))  # type: ignore[attr-defined]
    small.send_message(t, me, cid, uuid4(), "and the price?")
    joined = "\n".join(history_of(w.provider.requests[-1]))
    assert not any(s in joined for s in SECRETS)


# ---------------- secondary: capture ke bina (heuristic) ---------------------------------------
def test_uncaptured_conversation_history_is_redacted_by_heuristics(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world([plan("other", "ok")] * 4), actor(), tenants["a"]
    cid = w.conversations.create(t, me).id
    say(
        w,
        t,
        me,
        cid,
        "Hi, mera naam Ravi Sharma hai, mail ravi@example.com. Oak chair ka price?",
    )
    say(w, t, me, cid, "Ravi here again - and do you deliver to Mumbai by Friday?")
    say(w, t, me, cid, "thanks")
    third = history_of(w.provider.requests[-1])
    assert (
        third[0]
        == "Hi, mera naam [name] [name] hai, mail [redacted]. Oak chair ka price?"
    )
    assert third[2] == "[name] here again - and do you deliver to Mumbai by Friday?"
    assert "Mumbai" in third[2] and "Friday" in third[2]
    assert n(superuser, "leads", t) == 0
    rows = sql(superuser, "SELECT meta FROM messages WHERE conversation_id = :c", c=cid)
    assert not any(r.meta and PII_SEQ_KEY in r.meta for r in rows)


def test_assistant_messages_that_echo_the_name_are_redacted_too(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world([plan("other", "Nice to meet you Ravi!"), plan("other", "x")]),
        actor(),
        tenants["a"],
    )
    cid = w.conversations.create(t, me).id
    say(w, t, me, cid, "I'm Ravi, looking at the oak chair")
    say(w, t, me, cid, "price?")
    history = history_of(w.provider.requests[-1])
    assert history == [
        "I'm [name], looking at the oak chair",
        "Nice to meet you [name]!",
    ]


def test_current_message_is_sent_unredacted_but_only_for_this_turn(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = (
        make_world([plan("other", "a"), plan("other", "b")]),
        actor(),
        tenants["a"],
    )
    cid = w.conversations.create(t, me).id
    say(w, t, me, cid, "My name is Ravi Kumar, mail ravi.kumar@example.com")
    assert (
        texts(w.provider.requests[0])[-1]
        == "My name is Ravi Kumar, mail ravi.kumar@example.com"
    )
    say(w, t, me, cid, "ok")
    assert (
        history_of(w.provider.requests[1])[0]
        == "My name is [name] [name], mail [redacted]"
    )


def test_failed_details_do_not_set_the_marker(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    bad = [{"name": "capture_lead", "args": {"name": NAME, "email": "not-an-email"}}]
    script = [
        plan(),
        plan("share_details", "x", bad),
        plan("other", "sorry"),
        plan("other", "y"),
    ]
    w, me, t = make_world(script), actor(), tenants["a"]
    cid = lead_capture_conv(w, superuser, t, me)
    say(w, t, me, cid, "chair please")
    say(w, t, me, cid, "yes")
    say(w, t, me, cid, f"I am {NAME}, mail not-an-email@@x, phone 98765 43210")
    assert n(superuser, "leads", t) == 0
    rows = sql(superuser, "SELECT meta FROM messages WHERE conversation_id = :c", c=cid)
    assert not any(r.meta and PII_SEQ_KEY in r.meta for r in rows)
    say(w, t, me, cid, "hello?")
    joined = "\n".join(history_of(w.provider.requests[-1]))
    assert "98765" not in joined and "Ravi" not in joined and "Kumar" not in joined


# ---------------- regression: consent, idempotency, logs, audit ---------------------------------
def test_consent_still_matches_when_earlier_messages_contained_a_name(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, t = make_world([plan("other", "hello"), plan()]), actor(), tenants["a"]
    cid = w.conversations.create(t, me).id
    say(w, t, me, cid, "My name is Ravi Kumar, I want a chair")
    sql(
        superuser,
        "UPDATE conversations SET stage = 'lead_capture' WHERE id = :c",
        c=cid,
    )
    prompt = say(w, t, me, cid, "please send me a quote")
    assert prompt.reply == consent.CONSENT_TEXT
    ok = say(w, t, me, cid, "yes")
    assert ok.reply == consent.GRANT_REPLY
    assert n(superuser, "consent_records", t) == 1


def test_no_pii_in_logs_audit_or_errors_across_the_whole_flow(
    tenants: dict[str, UUID],
    make_world: Any,
    superuser: Engine,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    w, me, t, cid, captured, _ = captured_world(make_world, superuser, tenants, 1)
    say(w, t, me, cid, "thanks Ravi")
    # insert fail ho aur exception ke message me PII ho: turn use log/audit me nahi likhta
    monkeypatch.setattr(
        repo,
        "insert_lead_event",
        lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError(f"boom {EMAIL} Ravi Kumar 98765 43210")
        ),
    )
    w.provider._script.extend(
        [plan(), plan("share_details", "x", CAPTURE_CALL), plan("other", "y")]
    )  # type: ignore[attr-defined]
    other = lead_capture_conv(w, superuser, t, me)
    say(w, t, me, other, "chair")
    say(w, t, me, other, "yes")
    with pytest.raises(RuntimeError):
        say(w, t, me, other, CONTACT_TEXT)
    for secret in SECRETS:
        assert secret not in caplog.text, secret
    audit = json.dumps(
        sql(superuser, "SELECT detail FROM audit_events WHERE tenant_id = :t", t=t),
        default=str,
    )
    events = json.dumps(
        sql(superuser, "SELECT detail FROM lead_events WHERE tenant_id = :t", t=t),
        default=str,
    )
    for secret in SECRETS:
        assert secret not in audit and secret not in events, secret
    assert "lead.create" in audit_actions(superuser, t)


def test_tenant_b_history_is_independent_and_clean(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    w, me, a = make_world([plan("other", "ok")] * 3), actor(), tenants["a"]
    b = tenants["b"]
    ca = w.conversations.create(a, me).id
    cb = w.conversations.create(b, me).id
    say(w, a, me, ca, "I am Ravi Kumar, ravi.kumar@example.com")
    say(w, b, me, cb, "hello there")
    history = history_of(w.provider.requests[-1])
    assert history == []  # B ki history me A ka kuch nahi


def test_details_sent_before_consent_are_hidden_from_later_history(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    script = [
        plan("share_details", "x", CAPTURE_CALL),
        plan("other", "y"),
        plan("other", "z"),
    ]
    w, me, t = make_world(script), actor(), tenants["a"]
    cid = lead_capture_conv(w, superuser, t, me)
    first = say(w, t, me, cid, CONTACT_TEXT)
    assert first.reply == consent.CONSENT_TEXT  # consent pehle: capture nahi hua
    assert n(superuser, "leads", t) == 0 and n(superuser, "consent_records", t) == 0
    meta = sql(
        superuser,
        "SELECT meta FROM messages WHERE conversation_id = :c AND seq = :s",
        c=cid,
        s=first.assistant_seq,
    )[0][0]
    assert meta[PII_SEQ_KEY] == first.customer_seq
    say(w, t, me, cid, "yes")
    w.provider._script.append(plan("other", "later"))  # type: ignore[attr-defined]
    say(w, t, me, cid, "so what next?")
    joined = "\n".join(history_of(w.provider.requests[-1]))
    assert CONTACT_PLACEHOLDER in joined
    assert not any(s in joined for s in SECRETS)
    assert consent.CONSENT_TEXT in joined  # consent ka sawal-jawab samajh aata hai


def test_details_without_permission_are_also_hidden(
    tenants: dict[str, UUID], make_world: Any, superuser: Engine
) -> None:
    script = [
        plan("share_details", "x", CAPTURE_CALL),
        plan("other", "y"),
        plan("other", "z"),
    ]
    w, me, t = make_world(script), actor(CHAT | {"leads.capture"}), tenants["a"]
    weak = Actor(user_id=me.user_id, permissions=CHAT)
    cid = lead_capture_conv(w, superuser, t, me)
    out = say(w, t, weak, cid, CONTACT_TEXT)
    assert out.reply in (consent.NO_CAPTURE_REPLY, consent.CONSENT_TEXT)
    assert n(superuser, "leads", t) == 0
    w.provider._script.append(plan("other", "later"))  # type: ignore[attr-defined]
    say(w, t, weak, cid, "hello")
    joined = "\n".join(history_of(w.provider.requests[-1]))
    assert not any(s in joined for s in SECRETS)
