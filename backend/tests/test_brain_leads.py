"""Lead validation/encryption + consent flow + tool specs (unit, bina database)."""

import base64
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from pydantic import ValidationError

from app.brain import consent, consent_flow
from app.brain.consent_flow import ConsentContext
from app.brain.leads import (
    CaptureAck,
    CaptureLeadArgs,
    ContactError,
    LeadContact,
    capture_lead_handler,
    encrypt_lead,
    redact_contact,
    validate_contact,
)
from app.brain.planning import PlanResult
from app.brain.stages import Intent, Stage
from app.brain.state import ConsentState, Effect, TurnState
from app.brain.tools import ToolCall, ToolErrorKind
from app.brain.tools.handlers import build_registry, effect_tool_specs
from app.crypto import KeyProvider, blind_index, decrypt, load_key_provider

EMAIL, PHONE, NAME = "Ravi.Kumar@Example.COM", "+91 98765-43210", "  Ravi   Kumar "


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


# ---- validation / normalization -----------------------------------------------
def test_contact_is_normalized() -> None:
    c = validate_contact(NAME, EMAIL, PHONE)
    assert (c.name, c.email, c.phone) == (
        "Ravi Kumar",
        "ravi.kumar@example.com",
        "+919876543210",
    )


@pytest.mark.parametrize("email", ["a@b.co", "first+tag@sub.example.org", "X_Y@z-1.io"])
def test_valid_emails(email: str) -> None:
    assert validate_contact("Asha", email, None).email == email.casefold()


@pytest.mark.parametrize(
    "email",
    ["plain", "a@b", "a@@b.com", "@b.com", "a@.com", "a..b@c.com", "a b@c.com",
     "a@b..com", "a@-b.com", "ü@b.com", "a@b.c\nom", "x" * 65 + "@b.com",
     "a@" + "b" * 250 + ".com", "<a@b.com>"],
)  # fmt: skip
def test_invalid_emails(email: str) -> None:
    with pytest.raises(ContactError):
        validate_contact("Asha", email, None)


@pytest.mark.parametrize(
    "phone", ["+14155550123", "98765 43210", "(020) 7946-0958", "+44 20 7946 0958"]
)
def test_valid_phones(phone: str) -> None:
    out = validate_contact("Asha", None, phone).phone
    assert out is not None and out.startswith("+") and out[1:].isdigit()


@pytest.mark.parametrize(
    "phone",
    ["12345", "abc", "98765x43210", "+" + "1" * 16, "1" * 7, "--", "٩٨٧٦٥٤٣٢١٠"],
)
def test_invalid_phones(phone: str) -> None:
    with pytest.raises(ContactError):
        validate_contact("Asha", None, phone)


@pytest.mark.parametrize(
    "name", [None, "", "   ", "x" * 101, "12345", "a\x00b", "a\u202eb", "---"]
)
def test_invalid_names(name: str | None) -> None:
    with pytest.raises(ContactError):
        validate_contact(name, "a@b.co", None)


def test_email_or_phone_is_required() -> None:
    with pytest.raises(ContactError):
        validate_contact("Asha", None, None)
    with pytest.raises(ContactError):
        validate_contact("Asha", "", "")


def test_unicode_names_are_accepted_and_nfc() -> None:
    import unicodedata

    name = unicodedata.normalize("NFD", "José Álvarez")
    assert validate_contact(name, "j@x.es", None).name == unicodedata.normalize(
        "NFC", name
    )
    assert validate_contact("आशीष कुमार", "a@x.in", None).name == "आशीष कुमार"


def test_contact_repr_and_errors_never_echo_input() -> None:
    contact = validate_contact(NAME, EMAIL, PHONE)
    assert "ravi" not in repr(contact).lower() and "9876" not in repr(contact)
    assert "ravi" not in str(contact).lower()
    with pytest.raises(ContactError) as err:
        validate_contact("Asha", "secret-not-an-email", None)
    assert "secret" not in str(err.value)


# ---- tool args / result -----------------------------------------------------------
def test_capture_args_validate_and_forbid_ids() -> None:
    ok = CaptureLeadArgs(name="Asha", email="a@b.co")
    assert capture_lead_handler(None, ok) == CaptureAck(has_email=True, has_phone=False)
    for extra in ({"tenant_id": "x"}, {"conversation_id": "x"}, {"user_id": "x"}):
        with pytest.raises(ValidationError):
            CaptureLeadArgs(name="Asha", email="a@b.co", **extra)
    with pytest.raises(ValidationError) as err:
        CaptureLeadArgs(name="Asha", email="topsecret", phone=None)
    assert "topsecret" not in str(err.value.errors()[0]["msg"])


def test_ack_carries_no_contact_details() -> None:
    ack = capture_lead_handler(
        None, CaptureLeadArgs(name="Asha K", email="a@b.co", phone="9876543210")
    )
    dumped = json.dumps(ack.model_dump())
    assert "Asha" not in dumped and "a@b.co" not in dumped and "9876" not in dumped


def test_registry_has_capture_and_handoff_but_not_record_consent() -> None:
    registry = build_registry(lambda: None)  # type: ignore[arg-type,return-value]
    try:
        assert (
            "capture_lead" in registry.names
            and "request_human_handoff" in registry.names
        )
        assert "record_consent" not in registry.names
        assert {s.name for s in effect_tool_specs()} == {
            "capture_lead",
            "request_human_handoff",
        }
    finally:
        registry.close()


def _state(stage: Stage, perms: frozenset[str]) -> TurnState:
    return TurnState(
        tenant_id=uuid4(),
        conversation_id=uuid4(),
        user_id=uuid4(),
        permissions=perms,
        stage=stage,
    )


def test_registry_checks_leads_capture_before_the_handler_runs() -> None:
    registry = build_registry(lambda: None)  # type: ignore[arg-type,return-value]
    try:
        args = {"name": "Asha", "email": "a@b.co"}
        denied = _state(Stage.LEAD_CAPTURE, frozenset({"sales_brain.chat"}))
        state, res = registry.run(denied, ToolCall("capture_lead", args))
        assert res.error is ToolErrorKind.NOT_PERMITTED and state.effects == ()
        ok = _state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"}))
        state, res = registry.run(ok, ToolCall("capture_lead", args))
        assert (
            res.ok
            and len(state.effects) == 1
            and "a@b.co" not in json.dumps(res.for_llm())
        )
        wrong_stage = _state(Stage.DISCOVERY, frozenset({"leads.capture"}))
        _, res = registry.run(wrong_stage, ToolCall("capture_lead", args))
        assert res.error is ToolErrorKind.NOT_ALLOWED_IN_STAGE
        _, res = registry.run(ok, ToolCall("record_consent", {"prompt_seq": 1}))
        assert res.error is ToolErrorKind.NOT_FOUND  # LLM grant nahi maang sakta
        _, res = registry.run(ok, ToolCall("capture_lead", {**args, "tenant_id": "x"}))
        assert res.error is ToolErrorKind.INVALID_ARGS
    finally:
        registry.close()


# ---- encryption / AAD / blind index ------------------------------------------------
def test_each_field_decrypts_only_with_its_exact_aad(keys: KeyProvider) -> None:
    tenant, lead = uuid4(), uuid4()
    contact = validate_contact(NAME, EMAIL, PHONE)
    sealed = encrypt_lead(keys, tenant, lead, contact)

    def open_(blob: bytes, column: str, *, t=tenant, row=lead, table="leads") -> str:
        return decrypt(
            keys,
            blob,
            sealed.key_id,
            tenant_id=t,
            table=table,
            column=column,
            row_key=row,
        ).decode()

    assert open_(sealed.name_ciphertext, "name_ciphertext") == "Ravi Kumar"
    assert sealed.email_ciphertext and sealed.phone_ciphertext
    assert (
        open_(sealed.email_ciphertext, "email_ciphertext") == "ravi.kumar@example.com"
    )
    assert open_(sealed.phone_ciphertext, "phone_ciphertext") == "+919876543210"
    for bad in (
        {"column": "email_ciphertext"},  # galat column
        {"row": uuid4()},  # doosri row
        {"t": uuid4()},  # doosra tenant
        {"table": "consent_records"},  # doosri table
    ):
        with pytest.raises(InvalidTag):
            open_(sealed.name_ciphertext, **{"column": "name_ciphertext", **bad})  # type: ignore[arg-type]


def test_blind_indexes_match_crypto_utility_and_are_per_tenant(
    keys: KeyProvider,
) -> None:
    t1, t2 = uuid4(), uuid4()
    contact = validate_contact(NAME, EMAIL, PHONE)
    a = encrypt_lead(keys, t1, uuid4(), contact)
    b = encrypt_lead(keys, t2, uuid4(), contact)
    assert (
        a.email_blind_index
        == blind_index(keys, "ravi.kumar@example.com", tenant_id=t1)[0]
    )
    assert a.phone_blind_index == blind_index(keys, "+919876543210", tenant_id=t1)[0]
    assert (
        a.email_blind_index != b.email_blind_index
        and a.phone_blind_index != b.phone_blind_index
    )
    assert a.blind_index_key_id == "i1" and a.key_id == "d1"
    same = encrypt_lead(
        keys, t1, uuid4(), validate_contact("X", "RAVI.KUMAR@example.com", None)
    )
    assert same.email_blind_index == a.email_blind_index  # normalize ke baad barabar
    assert a.name_ciphertext != same.name_ciphertext  # nonce har baar naya


def test_email_only_and_phone_only_leave_the_other_columns_null(
    keys: KeyProvider,
) -> None:
    e = encrypt_lead(keys, uuid4(), uuid4(), LeadContact("A", email="a@b.co"))
    assert (
        e.phone_ciphertext is None
        and e.phone_blind_index is None
        and e.email_blind_index
    )
    p = encrypt_lead(keys, uuid4(), uuid4(), LeadContact("A", phone="+4915112345678"))
    assert (
        p.email_ciphertext is None
        and p.email_blind_index is None
        and p.phone_blind_index
    )


def test_redaction_hides_email_and_phone_only() -> None:
    out = redact_contact("mail ravi@example.com or call +91 98765 43210 about 2 chairs")
    assert "ravi@" not in out and "98765" not in out and "2 chairs" in out
    assert redact_contact("order 12345") == "order 12345"


# ---- consent flow (pure) ------------------------------------------------------------
def _plan(state: TurnState, reply: str = "llm text") -> PlanResult:
    return PlanResult(state=state, reply=reply)


def test_pending_yes_creates_consent_effect_without_llm_and_moves_to_follow_up() -> (
    None
):
    state = _state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"}))
    ctx = ConsentContext(prompt_seq=6)
    out = consent_flow.resolve_pending(
        state, ctx, text="haan ji", customer_seq=7, can_capture=True
    )
    assert out is not None and out.reply == consent.GRANT_REPLY and out.llm_calls == 0
    assert (
        out.state.stage is Stage.FOLLOW_UP and out.state.consent is ConsentState.GRANTED
    )
    assert out.state.effects == (
        Effect(
            tool="record_consent",
            args={"prompt_seq": 6, "evidence_seq": 7, "evidence": "haan ji"},
        ),
    )


def test_pending_no_ambiguous_and_second_ambiguous() -> None:
    state = _state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"}))
    no = consent_flow.resolve_pending(
        state,
        ConsentContext(prompt_seq=2),
        text="no thanks",
        customer_seq=3,
        can_capture=True,
    )
    assert (
        no is not None and no.reply == consent.DECLINE_REPLY and no.state.effects == ()
    )
    assert (
        no.state.stage is Stage.FOLLOW_UP and no.state.intent is Intent.DECLINE_CONSENT
    )
    first = consent_flow.resolve_pending(
        state,
        ConsentContext(prompt_seq=2),
        text="hmm",
        customer_seq=3,
        can_capture=True,
    )
    assert first is not None and first.reply == consent.CLARIFY_REPLY
    assert (
        first.state.consent is ConsentState.AMBIGUOUS_ONCE
        and first.state.stage is Stage.LEAD_CAPTURE
    )
    second = consent_flow.resolve_pending(
        state,
        ConsentContext(prompt_seq=2, ambiguous=1),
        text="hmm",
        customer_seq=3,
        can_capture=True,
    )
    assert (
        second is not None
        and second.reply == consent.DECLINE_REPLY
        and second.state.effects == ()
    )


def test_pending_is_ignored_when_stale_or_not_in_lead_capture() -> None:
    state = _state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"}))
    assert (
        consent_flow.resolve_pending(
            state,
            ConsentContext(prompt_seq=2),
            text="yes",
            customer_seq=9,
            can_capture=True,
        )
        is None
    )
    assert (
        consent_flow.resolve_pending(
            state, ConsentContext(), text="yes", customer_seq=3, can_capture=True
        )
        is None
    )
    other = _state(Stage.DISCOVERY, frozenset({"leads.capture"}))
    assert (
        consent_flow.resolve_pending(
            other,
            ConsentContext(prompt_seq=2),
            text="yes",
            customer_seq=3,
            can_capture=True,
        )
        is None
    )


def test_pending_without_permission_grants_nothing() -> None:
    state = _state(Stage.LEAD_CAPTURE, frozenset())
    out = consent_flow.resolve_pending(
        state,
        ConsentContext(prompt_seq=2),
        text="yes",
        customer_seq=3,
        can_capture=False,
    )
    assert (
        out is not None
        and out.reply == consent.NO_CAPTURE_REPLY
        and out.state.effects == ()
    )
    assert out.security_events == (consent_flow.DENIED_EVENT,)


def test_after_planning_emits_fixed_consent_text_and_drops_capture_effects() -> None:
    state = _state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"})).with_effect(
        Effect(tool="capture_lead", args={"name": "A", "email": "a@b.co"})
    )
    out = consent_flow.after_planning(
        _plan(state, "give me your email"),
        ConsentContext(),
        can_capture=True,
        previous_stage=Stage.LEAD_CAPTURE,
    )
    assert (
        out.reply == consent.CONSENT_TEXT and out.state.consent is ConsentState.PROMPTED
    )
    assert out.state.effects == ()


def test_after_planning_lets_llm_capture_only_with_a_live_grant() -> None:
    state = _state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"})).with_effect(
        Effect(tool="capture_lead", args={"name": "A", "email": "a@b.co"})
    )
    kept = consent_flow.after_planning(
        _plan(state),
        ConsentContext(has_grant=True),
        can_capture=True,
        previous_stage=Stage.LEAD_CAPTURE,
    )
    assert kept.reply == "llm text" and len(kept.state.effects) == 1
    done = consent_flow.after_planning(
        _plan(state),
        ConsentContext(has_grant=True, has_lead=True),
        can_capture=True,
        previous_stage=Stage.LEAD_CAPTURE,
    )
    assert done.reply == consent.ALREADY_CAPTURED_REPLY and done.state.effects == ()


def test_after_planning_other_paths_are_untouched_or_safe() -> None:
    discovery = _plan(_state(Stage.DISCOVERY, frozenset({"leads.capture"})))
    assert (
        consent_flow.after_planning(
            discovery,
            ConsentContext(),
            can_capture=True,
            previous_stage=Stage.LEAD_CAPTURE,
        )
        is discovery
    )
    handoff = PlanResult(
        state=_state(Stage.HUMAN_HANDOFF, frozenset()),
        reply="x",
        handoff_reason="policy",
    )
    assert (
        consent_flow.after_planning(
            handoff,
            ConsentContext(),
            can_capture=True,
            previous_stage=Stage.LEAD_CAPTURE,
        )
        is handoff
    )
    human = _state(Stage.LEAD_CAPTURE, frozenset({"sales_brain.chat"})).with_effect(
        Effect(tool="request_human_handoff", args={})
    )
    planned = _plan(human)
    assert (
        consent_flow.after_planning(
            planned,
            ConsentContext(),
            can_capture=True,
            previous_stage=Stage.LEAD_CAPTURE,
        )
        is planned
    )
    denied = consent_flow.after_planning(
        _plan(_state(Stage.LEAD_CAPTURE, frozenset())),
        ConsentContext(),
        can_capture=False,
        previous_stage=Stage.LEAD_CAPTURE,
    )
    assert denied.reply == consent.NO_CAPTURE_REPLY and denied.security_events == (
        "lead.capture_denied",
    )


def test_llm_consent_labels_cannot_move_the_stage() -> None:
    for label in (Intent.GIVE_CONSENT, Intent.DECLINE_CONSENT):
        moved = _state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"})).with_intent(
            label
        )
        assert (
            moved.stage is Stage.FOLLOW_UP
        )  # table me ye edge hai (sirf matcher ke liye)
        out = consent_flow.after_planning(
            _plan(moved, "consent given!"),
            ConsentContext(),
            can_capture=True,
            previous_stage=Stage.LEAD_CAPTURE,
        )
        assert (
            out.reply == consent.CONSENT_TEXT and out.state.stage is Stage.LEAD_CAPTURE
        )
        assert out.state.intent is Intent.OTHER and out.state.effects == ()
    other = _state(Stage.DISCOVERY, frozenset()).with_intent(Intent.GIVE_CONSENT)
    kept = consent_flow.after_planning(
        _plan(other), ConsentContext(), can_capture=True, previous_stage=Stage.DISCOVERY
    )
    assert kept.state.stage is Stage.DISCOVERY and kept.state.intent is Intent.OTHER


def test_contact_shared_flag_is_set_for_every_capture_branch() -> None:
    capture = Effect(tool="capture_lead", args={})
    for ctx, can in (
        (ConsentContext(), True),  # consent nahi
        (ConsentContext(has_grant=True), True),  # grant hai
        (ConsentContext(has_lead=True), True),  # lead pehle se
        (ConsentContext(), False),  # permission nahi
    ):
        state = _state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"})).with_effect(
            capture
        )
        out = consent_flow.after_planning(
            _plan(state), ctx, can_capture=can, previous_stage=Stage.LEAD_CAPTURE
        )
        assert out.contact_shared is True
    none = consent_flow.after_planning(
        _plan(_state(Stage.LEAD_CAPTURE, frozenset({"leads.capture"}))),
        ConsentContext(),
        can_capture=True,
        previous_stage=Stage.LEAD_CAPTURE,
    )
    assert none.contact_shared is False
