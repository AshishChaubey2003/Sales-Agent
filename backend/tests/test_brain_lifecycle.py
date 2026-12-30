"""Lifecycle rules, errors, planning aur turn ke pure hisse: database ke bina."""

import json
from uuid import uuid4

import pytest

from app.brain import errors, lifecycle, planning, stages
from app.brain.lifecycle import Actor
from app.brain.llm import FakeProvider, LlmError, LlmErrorKind, LlmMessage
from app.brain.stages import Stage, Status
from app.brain.state import TurnState
from app.brain.tools import ToolRegistry
from app.brain.turn import CONTENT_MAX_CHARS, normalize_content


def state(stage: Stage = Stage.GREETING) -> TurnState:
    return TurnState(
        tenant_id=uuid4(),
        conversation_id=uuid4(),
        user_id=uuid4(),
        stage=stage,
        permissions=frozenset({"sales_brain.chat", "business.read"}),
    )


def plan_json(**over: object) -> str:
    base = {"intent": "greet", "reply": "hi", "tool_calls": []}
    return json.dumps({**base, **over})


def test_status_transitions_only_leave_active() -> None:
    assert lifecycle.can_transition(Status.ACTIVE, Status.CLOSED)
    assert lifecycle.can_transition(Status.ACTIVE, Status.HANDED_OFF)
    for old in (Status.CLOSED, Status.HANDED_OFF):
        for new in Status:
            assert not lifecycle.can_transition(old, new)
    with pytest.raises(errors.InvalidTransition):
        lifecycle.require_transition(Status.CLOSED, Status.ACTIVE)


def test_permission_helpers() -> None:
    me = Actor(user_id=uuid4(), permissions=frozenset({"conversations.read"}))
    lifecycle.require_permission(me, "conversations.read")
    lifecycle.require_permission(me, ("x", "conversations.read"))
    with pytest.raises(errors.PermissionDenied):
        lifecycle.require_permission(me, "sales_brain.chat")
    lifecycle.require_owner_or_reader(me, me.user_id)
    with pytest.raises(errors.ConversationForbidden):
        lifecycle.require_owner_or_reader(me, uuid4())
    boss = Actor(user_id=uuid4(), permissions=frozenset({"conversations.read_all"}))
    lifecycle.require_owner_or_reader(boss, uuid4())


def test_error_codes_are_stable() -> None:
    assert errors.TurnInProgress("x", retry_after=3).retry_after == 3
    codes = {
        errors.ConversationNotFound: "not_found",
        errors.ConversationClosed: "conversation_closed",
        errors.IdempotencyMismatch: "idempotency_mismatch",
        errors.Superseded: "superseded",
        errors.DuplicateUnresolved: "duplicate_unresolved",
    }
    for cls, code in codes.items():
        assert cls("m").code == code


def test_content_is_normalised_and_bounded() -> None:
    assert normalize_content("  e\u0301  ") == "\u00e9"  # NFC
    assert normalize_content("x" * CONTENT_MAX_CHARS)
    for bad in ("", " \t\n", "x" * (CONTENT_MAX_CHARS + 1)):
        with pytest.raises(errors.InvalidInput):
            normalize_content(bad)


def registry() -> ToolRegistry:
    return ToolRegistry([], session_factory=lambda: None)  # type: ignore[arg-type,return-value]


def test_plan_happy_path_moves_stage_by_table_not_by_llm() -> None:
    result = planning.run_planning(
        FakeProvider([plan_json(intent="ask_catalog", reply="chairs")]),
        registry(),
        state(),
        [LlmMessage("user", "hi")],
    )
    assert result.state.stage is stages.advance(
        Stage.GREETING, stages.Intent.ASK_CATALOG
    )
    assert result.reply == "chairs" and result.handoff_reason is None


def test_plan_rejects_extra_fields_and_too_many_calls() -> None:
    call = {"name": "get_business_hours", "args": {}}
    for bad in (
        plan_json(stage="closed"),
        plan_json(tool_calls=[call] * 5),
        plan_json(intent="invented"),
        plan_json(reply="x" * 2001),
        "[]",
    ):
        out = planning.run_planning(FakeProvider([bad, bad]), registry(), state(), [])
        assert out.handoff_reason == "validation_failed"
        assert out.state.stage is Stage.HUMAN_HANDOFF


@pytest.mark.parametrize("kind", list(LlmErrorKind))
def test_every_llm_error_kind_becomes_llm_unavailable(kind: LlmErrorKind) -> None:
    out = planning.run_planning(FakeProvider([LlmError(kind)]), registry(), state(), [])
    assert (
        out.handoff_reason == "llm_unavailable" and out.reply == planning.HANDOFF_REPLY
    )


def test_handoff_from_terminal_stage_keeps_stage() -> None:
    done = planning.handoff_result(state(Stage.CLOSED), "policy")
    assert done.state.stage is Stage.CLOSED


def test_empty_reply_after_tool_limit_is_validation_failed() -> None:
    out = planning.run_planning(
        FakeProvider([plan_json(reply="  ")]), registry(), state(), []
    )
    assert out.handoff_reason == "validation_failed"
