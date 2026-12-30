"""Brain state machine: transition table, legality, tool gating, TurnState budgets.

Pure unit tests: koi database, LLM ya network nahi.
"""

import re
from pathlib import Path
from uuid import uuid4

import pytest

from app.brain import stages
from app.brain.stages import Intent, Stage, Status
from app.brain.state import BudgetExhausted, ConsentState, Facts, TurnState

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "0016_conversations_leads.py"
)


def _state(stage: Stage = Stage.GREETING, **extra: object) -> TurnState:
    return TurnState(
        tenant_id=uuid4(),
        conversation_id=uuid4(),
        user_id=uuid4(),
        stage=stage,
        **extra,  # pyright: ignore[reportArgumentType]
    )


def test_stage_and_status_values_match_migration_0016() -> None:
    sql = MIGRATION.read_text()
    for value in [*(s.value for s in Stage), *(s.value for s in Status)]:
        assert f"'{value}'" in sql
    # Koi extra stage jo DB check me nahi: migration ke stage check ko parse karo.
    match = re.search(r"stage IN \(([^)]*)\)", sql)
    assert match
    assert set(re.findall(r"'(\w+)'", match.group(1))) == {s.value for s in Stage}


@pytest.mark.parametrize(("key", "expected"), list(stages.TRANSITIONS.items()))
def test_every_table_row(key: tuple[Stage, Intent], expected: Stage) -> None:
    assert stages.advance(*key) is expected
    assert stages.is_legal(key[0], expected)


@pytest.mark.parametrize("stage", list(Stage))
@pytest.mark.parametrize("intent", list(Intent))
def test_exhaustive_stage_by_intent(stage: Stage, intent: Intent) -> None:
    new = stages.advance(stage, intent)
    assert isinstance(new, Stage)
    assert stages.is_legal(stage, new)
    if (stage, intent) not in stages.TRANSITIONS:
        assert new is stage  # unknown pair → stay
    if stage in stages.TERMINAL_STAGES:
        assert new is stage  # terminal kabhi nahi hilta


def test_table_has_no_self_loops_or_terminal_sources() -> None:
    for (old, _intent), new in stages.TRANSITIONS.items():
        assert old not in stages.TERMINAL_STAGES
        assert old is not new


def test_illegal_edges_are_rejected() -> None:
    assert not stages.is_legal(Stage.CLOSED, Stage.GREETING)
    assert not stages.is_legal(Stage.HUMAN_HANDOFF, Stage.DISCOVERY)
    assert not stages.is_legal(Stage.GREETING, Stage.LEAD_CAPTURE)  # kud padna nahi
    assert not stages.is_legal(Stage.DISCOVERY, Stage.GREETING)  # peeche nahi


@pytest.mark.parametrize("stage", sorted(stages.ACTIVE_STAGES))
def test_system_can_always_hand_off_or_close_active_stage(stage: Stage) -> None:
    assert stages.is_legal(stage, Stage.HUMAN_HANDOFF)
    assert stages.is_legal(stage, Stage.CLOSED)


def test_every_active_stage_reaches_handoff_and_close_by_intent() -> None:
    for stage in stages.ACTIVE_STAGES - {Stage.GREETING}:
        assert stages.advance(stage, Intent.ASK_HUMAN) is Stage.HUMAN_HANDOFF
        assert stages.advance(stage, Intent.FAREWELL) is Stage.CLOSED


def test_consent_answer_only_counts_in_lead_capture() -> None:
    for stage in stages.ACTIVE_STAGES - {Stage.LEAD_CAPTURE}:
        assert stages.advance(stage, Intent.GIVE_CONSENT) is stage
        assert stages.advance(stage, Intent.DECLINE_CONSENT) is stage
    assert stages.advance(Stage.LEAD_CAPTURE, Intent.GIVE_CONSENT) is Stage.FOLLOW_UP


def test_status_for_stage() -> None:
    assert stages.status_for(Stage.HUMAN_HANDOFF) is Status.HANDED_OFF
    assert stages.status_for(Stage.CLOSED) is Status.CLOSED
    for stage in stages.ACTIVE_STAGES:
        assert stages.status_for(stage) is Status.ACTIVE


def test_tools_are_gated_by_stage() -> None:
    for stage in stages.ACTIVE_STAGES:
        tools = stages.allowed_tools(stage)
        assert tools >= stages.READ_TOOLS
        assert stages.HANDOFF_TOOL in tools
        assert (tools >= stages.CONSENT_TOOLS) is (stage is Stage.LEAD_CAPTURE)
    for stage in stages.TERMINAL_STAGES:
        assert stages.allowed_tools(stage) == frozenset()
        assert stages.max_rounds(stage) == 0


def test_limits_are_the_locked_ones() -> None:
    assert stages.MAX_TOOL_CALLS_PER_TURN == 4
    assert stages.MAX_TOOL_ROUNDS_PER_TURN == 2
    assert stages.max_rounds(Stage.DISCOVERY) == 2


def test_two_objections_offer_handoff() -> None:
    state = _state(Stage.DISCOVERY)
    state = state.with_intent(Intent.OBJECT)
    assert state.stage is Stage.OBJECTION_HANDLING
    assert not state.offer_handoff
    state = state.with_intent(Intent.OBJECT)
    assert state.offer_handoff
    assert state.stage is Stage.OBJECTION_HANDLING  # peshkash, zabardasti nahi


def test_turn_state_is_frozen_and_with_intent_returns_new_object() -> None:
    state = _state()
    moved = state.with_intent(Intent.ASK_CATALOG)
    assert state.stage is Stage.GREETING
    assert moved.stage is Stage.DISCOVERY
    assert moved.intent is Intent.ASK_CATALOG
    with pytest.raises(ValueError):  # noqa: PT011  (pydantic ValidationError)
        state.stage = Stage.CLOSED  # pyright: ignore[reportAttributeAccessIssue]


def test_terminal_state_stays_terminal_with_any_intent() -> None:
    state = _state(Stage.CLOSED)
    assert state.is_terminal
    for intent in Intent:
        assert state.with_intent(intent).stage is Stage.CLOSED
    assert not state.can_use_tool("search_catalog")


def test_tool_permission_by_stage_and_budget() -> None:
    state = _state(Stage.DISCOVERY)
    assert state.can_use_tool("search_catalog")
    assert not state.can_use_tool("capture_lead")  # lead_capture se pehle nahi
    assert not state.can_use_tool("drop_tables")  # anjaan tool
    assert _state(Stage.LEAD_CAPTURE).can_use_tool("capture_lead")


def test_tool_call_budget_is_four() -> None:
    state = _state(Stage.DISCOVERY)
    for _ in range(4):
        assert state.can_use_tool("search_catalog")
        state = state.after_tool_call()
    assert state.tool_calls_used == 4
    assert not state.can_use_tool("search_catalog")
    with pytest.raises(BudgetExhausted):
        state.after_tool_call()


def test_round_budget_is_two_and_zero_when_terminal() -> None:
    state = _state(Stage.DISCOVERY).after_round().after_round()
    assert state.rounds_used == 2
    with pytest.raises(BudgetExhausted):
        state.after_round()
    with pytest.raises(BudgetExhausted):
        _state(Stage.CLOSED).after_round()


def test_state_validation() -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        _state(tool_calls_used=-1)
    with pytest.raises(ValueError):  # noqa: PT011
        TurnState(
            tenant_id=uuid4(),
            conversation_id=uuid4(),
            user_id=uuid4(),
            surprise="x",  # pyright: ignore[reportCallIssue]
        )
    with pytest.raises(ValueError):  # noqa: PT011
        Facts(interest="x" * 201)
    assert _state().consent is ConsentState.NONE
