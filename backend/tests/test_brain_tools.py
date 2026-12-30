"""Tool registry with fake tools: validation, permissions, stages, limits, errors, logs.

Koi network ya asli tool nahi. READ tool ke liye StubSession (database integration
test_brain_tools_integration.py me hai).
"""

import logging
import threading
import time
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.brain import stages
from app.brain.stages import Stage
from app.brain.state import Effect, TurnState
from app.brain.tools import (
    CATALOG,
    ToolCall,
    ToolContext,
    ToolErrorKind,
    ToolFailure,
    ToolKind,
    ToolRegistry,
    ToolSpec,
)
from app.brain.tools.registry import MAX_RESULT_BYTES

PII = "ravi.private@example.com"
ALL_PERMS = frozenset({"business.read", "leads.capture", "sales_brain.chat"})


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(max_length=50)


class Echo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str = ""


class Contact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=100)


class Big(BaseModel):
    blob: str


def state(
    stage: Stage = Stage.DISCOVERY, perms: frozenset[str] = ALL_PERMS, **extra: Any
) -> TurnState:
    return TurnState(
        tenant_id=uuid4(),
        conversation_id=uuid4(),
        user_id=uuid4(),
        stage=stage,
        permissions=perms,
        **extra,
    )


class StubSession:
    """Session ki jagah: with-block, begin(), execute() record karta hai."""

    def __init__(self, log: list[str]) -> None:
        self.log = log

    def __enter__(self) -> "StubSession":
        return self

    def __exit__(self, *exc: object) -> None:
        self.log.append("closed")

    @contextmanager
    def begin(self):  # noqa: ANN201
        self.log.append("begin")
        yield
        self.log.append("commit")

    def execute(self, statement: object, params: dict[str, Any] | None = None) -> None:
        self.log.append(f"{statement} {params}")


def read_spec(name: str = "search_catalog", handler: Any = None, **kw: Any) -> ToolSpec:
    return ToolSpec(
        name=name,
        description="fake read",
        input_model=Query,
        output_model=Echo,
        handler=handler or (lambda ctx, args: Echo(value=args.query)),
        permission="business.read",
        kind=ToolKind.READ,
        **kw,
    )


def effect_spec(name: str = "capture_lead", handler: Any = None, **kw: Any) -> ToolSpec:
    return ToolSpec(
        name=name,
        description="fake effect",
        input_model=Contact,
        output_model=Echo,
        handler=handler or (lambda ctx, args: Echo(value="queued")),
        permission="leads.capture",
        kind=ToolKind.EFFECT,
        **kw,
    )


def registry(*specs: ToolSpec, log: list[str] | None = None) -> ToolRegistry:
    sink = log if log is not None else []
    return ToolRegistry(specs, session_factory=lambda: StubSession(sink))  # pyright: ignore[reportArgumentType]


# ---- registration ----------------------------------------------------------


def test_catalog_matches_stage_tool_sets_and_permissions() -> None:
    assert set(CATALOG) == stages.READ_TOOLS | stages.CONSENT_TOOLS | {
        stages.HANDOFF_TOOL
    }
    for name in stages.CONSENT_TOOLS:
        assert CATALOG[name] == ("leads.capture", ToolKind.EFFECT)
    for name in stages.READ_TOOLS:
        assert CATALOG[name] == ("business.read", ToolKind.READ)
    assert CATALOG[stages.HANDOFF_TOOL][0] == "sales_brain.chat"


def test_cannot_register_unapproved_or_weakened_tools() -> None:
    reg = registry()
    with pytest.raises(ValueError, match="not an approved tool"):
        reg.register(read_spec("drop_tables"))
    weaker = effect_spec()
    weaker = ToolSpec(**{**weaker.__dict__, "permission": "business.read"})
    with pytest.raises(ValueError, match="must use"):
        reg.register(weaker)
    wrong_kind = ToolSpec(**{**read_spec().__dict__, "kind": ToolKind.EFFECT})
    with pytest.raises(ValueError, match="must use"):
        reg.register(wrong_kind)


def test_duplicate_registration_refused() -> None:
    reg = registry(read_spec())
    with pytest.raises(ValueError, match="already registered"):
        reg.register(read_spec())


def test_input_model_must_forbid_extra_and_not_take_tenant_ids() -> None:
    class Loose(BaseModel):
        query: str

    class Sneaky(BaseModel):
        model_config = ConfigDict(extra="forbid")
        tenant_id: UUID

    base = read_spec().__dict__
    for model, message in ((Loose, "extra='forbid'"), (Sneaky, "must not supply")):
        with pytest.raises(ValueError, match=message):
            registry().register(ToolSpec(**{**base, "input_model": model}))
    with pytest.raises(ValueError, match="timeout"):
        registry().register(read_spec(timeout_seconds=0))
    with pytest.raises(ValueError, match="timeout"):
        registry().register(read_spec(timeout_seconds=31))


# ---- what the LLM sees ------------------------------------------------------


def test_describe_filters_by_stage_and_permission() -> None:
    reg = registry(read_spec(), effect_spec())
    names = lambda s: [d["name"] for d in reg.describe(s)]  # noqa: E731
    assert names(state(Stage.DISCOVERY)) == ["search_catalog"]
    assert names(state(Stage.LEAD_CAPTURE)) == ["capture_lead", "search_catalog"]
    assert names(state(Stage.LEAD_CAPTURE, frozenset({"business.read"}))) == [
        "search_catalog"
    ]
    assert names(state(Stage.CLOSED)) == []
    schema = reg.describe(state(Stage.DISCOVERY))[0]
    assert schema["parameters"]["properties"]["query"]["maxLength"] == 50
    assert "tenant_id" not in schema["parameters"]["properties"]


# ---- success ----------------------------------------------------------------


def test_read_tool_runs_in_tenant_transaction_with_statement_timeout() -> None:
    log: list[str] = []
    seen: list[ToolContext] = []

    def handler(ctx: ToolContext, args: Query) -> Echo:
        seen.append(ctx)
        return Echo(value=args.query)

    s = state()
    new, result = registry(read_spec(handler=handler), log=log).run(
        s, ToolCall("search_catalog", {"query": "shoes"})
    )
    assert result.ok and result.data == {"value": "shoes"}
    assert result.for_llm() == {
        "tool": "search_catalog",
        "ok": True,
        "data": {"value": "shoes"},
    }
    assert new.tool_calls_used == 1 and s.tool_calls_used == 0
    assert log[0] == "begin"
    assert "set_config('app.tenant_id'" in log[1] and str(s.tenant_id) in log[1]
    assert "statement_timeout" in log[2] and "'4000'" in log[2]
    assert log[-2:] == ["commit", "closed"]
    (ctx,) = seen
    assert (ctx.tenant_id, ctx.conversation_id, ctx.user_id) == (
        s.tenant_id,
        s.conversation_id,
        s.user_id,
    )
    assert ctx.session is not None


def test_effect_tool_gets_no_database_and_adds_pending_effect_once() -> None:
    sessions: list[object] = []

    def handler(ctx: ToolContext, args: Contact) -> Echo:
        sessions.append(ctx.session)
        return Echo(value="queued")

    log: list[str] = []
    reg = registry(effect_spec(handler=handler), log=log)
    s = state(Stage.LEAD_CAPTURE)
    s1, r1 = reg.run(s, ToolCall("capture_lead", {"email": "a@b.c"}))
    assert r1.ok and s1.effects == (
        Effect(tool="capture_lead", args={"email": "a@b.c"}),
    )
    s2, r2 = reg.run(s1, ToolCall("capture_lead", {"email": "a@b.c"}))
    assert r2.ok and s2.effects == s1.effects  # duplicate: dobara nahi
    s3, _ = reg.run(s2, ToolCall("capture_lead", {"email": "other@b.c"}))
    assert len(s3.effects) == 2
    assert sessions == [None, None, None] and log == []  # DB chhua hi nahi


def test_failed_effect_tool_adds_no_effect() -> None:
    def boom(ctx: ToolContext, args: Contact) -> Echo:
        raise ToolFailure(ToolErrorKind.INVALID_ARGS, "bad email")

    s, r = registry(effect_spec(handler=boom)).run(
        state(Stage.LEAD_CAPTURE), ToolCall("capture_lead", {"email": "x"})
    )
    assert not r.ok and s.effects == ()


# ---- authorization ----------------------------------------------------------


def test_unknown_tool_is_not_found_and_costs_budget() -> None:
    s, r = registry(read_spec()).run(state(), ToolCall("nope", {}))
    assert (r.ok, r.error) == (False, ToolErrorKind.NOT_FOUND)
    assert s.tool_calls_used == 1


def test_registered_tool_missing_from_registry_is_not_found() -> None:
    _, r = registry().run(state(), ToolCall("search_catalog", {"query": "x"}))
    assert r.error is ToolErrorKind.NOT_FOUND


@pytest.mark.parametrize("stage", sorted(stages.ACTIVE_STAGES - {Stage.LEAD_CAPTURE}))
@pytest.mark.parametrize("name", sorted(stages.CONSENT_TOOLS))
def test_consent_and_capture_tools_refused_outside_lead_capture(
    stage: Stage, name: str
) -> None:
    ran: list[int] = []
    spec = effect_spec(name, handler=lambda c, a: ran.append(1) or Echo())
    s, r = registry(spec).run(state(stage), ToolCall(name, {"email": "a@b.c"}))
    assert r.error is ToolErrorKind.NOT_ALLOWED_IN_STAGE
    assert ran == [] and s.effects == ()


@pytest.mark.parametrize("stage", sorted(stages.TERMINAL_STAGES))
def test_nothing_runs_in_terminal_stages(stage: Stage) -> None:
    _, r = registry(read_spec()).run(
        state(stage), ToolCall("search_catalog", {"query": "x"})
    )
    assert r.error is ToolErrorKind.NOT_ALLOWED_IN_STAGE


def test_permission_checked_before_execution() -> None:
    ran: list[int] = []
    spec = read_spec(handler=lambda c, a: ran.append(1) or Echo())
    _, r = registry(spec).run(
        state(perms=frozenset({"tenant.read"})),
        ToolCall("search_catalog", {"query": "x"}),
    )
    assert r.error is ToolErrorKind.NOT_PERMITTED and r.message == "permission denied"
    assert ran == []


def test_agent_without_leads_capture_cannot_capture() -> None:
    perms = frozenset({"business.read", "sales_brain.chat"})
    ran: list[int] = []
    reg = registry(effect_spec(handler=lambda c, a: ran.append(1) or Echo()))
    _, r = reg.run(
        state(Stage.LEAD_CAPTURE, perms), ToolCall("capture_lead", {"email": "a@b.c"})
    )
    assert r.error is ToolErrorKind.NOT_PERMITTED and ran == []


# ---- argument validation ----------------------------------------------------


@pytest.mark.parametrize("args", [None, "string", ["list"], 5])
def test_non_object_args_invalid(args: Any) -> None:
    _, r = registry(read_spec()).run(state(), ToolCall("search_catalog", args))
    assert r.error is ToolErrorKind.INVALID_ARGS


def test_extra_missing_and_too_long_args_invalid_without_echoing_values() -> None:
    reg = registry(read_spec())
    s = state()
    bad = (
        ({}, "query: missing"),
        ({"query": "x", "tenant_id": str(uuid4())}, "tenant_id: extra_forbidden"),
        ({"query": PII * 10}, "query: string_too_long"),
    )
    for args, expected in bad:
        s, r = reg.run(s, ToolCall("search_catalog", args))
        assert r.error is ToolErrorKind.INVALID_ARGS
        assert expected in (r.message or "")
        assert PII not in (r.message or "")


def test_llm_cannot_inject_tenant_into_handler_context() -> None:
    seen: list[ToolContext] = []
    reg = registry(read_spec(handler=lambda c, a: seen.append(c) or Echo()))
    s = state()
    _, r = reg.run(
        s, ToolCall("search_catalog", {"query": "x", "tenant_id": str(uuid4())})
    )
    assert r.error is ToolErrorKind.INVALID_ARGS and seen == []


# ---- limits -----------------------------------------------------------------


def test_fifth_call_in_a_turn_is_refused_and_not_executed() -> None:
    ran: list[int] = []
    reg = registry(read_spec(handler=lambda c, a: ran.append(1) or Echo()))
    s = state()
    for _ in range(4):
        s, r = reg.run(s, ToolCall("search_catalog", {"query": "x"}))
        assert r.ok
    s, r = reg.run(s, ToolCall("search_catalog", {"query": "x"}))
    assert r.error is ToolErrorKind.BUDGET_EXHAUSTED
    assert s.tool_calls_used == 4 and len(ran) == 4


def test_invalid_calls_also_use_the_budget() -> None:
    reg = registry(read_spec())
    s = state()
    for _ in range(4):
        s, _ = reg.run(s, ToolCall("search_catalog", {}))
    _, r = reg.run(s, ToolCall("search_catalog", {"query": "ok"}))
    assert r.error is ToolErrorKind.BUDGET_EXHAUSTED


def test_round_limit_two_and_calls_in_a_round_stop_at_four() -> None:
    reg = registry(read_spec())
    s = state()
    calls = [ToolCall("search_catalog", {"query": str(i)}) for i in range(6)]
    s, results = reg.run_round(s, calls)
    assert [r.ok for r in results] == [True] * 4 + [False] * 2
    assert results[-1].error is ToolErrorKind.BUDGET_EXHAUSTED
    assert (s.rounds_used, s.tool_calls_used) == (1, 4)
    s, results = reg.run_round(s, calls[:1])  # round 2: calls khatam
    assert results[0].error is ToolErrorKind.BUDGET_EXHAUSTED and s.rounds_used == 2
    before = s
    s, results = reg.run_round(s, calls[:1])  # round 3: mana
    assert results[0].error is ToolErrorKind.BUDGET_EXHAUSTED
    assert s == before


def test_two_rounds_each_with_calls_within_budget() -> None:
    reg = registry(read_spec())
    s, r1 = reg.run_round(state(), [ToolCall("search_catalog", {"query": "a"})] * 2)
    s, r2 = reg.run_round(s, [ToolCall("search_catalog", {"query": "b"})] * 2)
    assert all(r.ok for r in r1 + r2) and (s.rounds_used, s.tool_calls_used) == (2, 4)
    _, r3 = reg.run_round(s, [ToolCall("search_catalog", {"query": "c"})])
    assert r3[0].error is ToolErrorKind.BUDGET_EXHAUSTED


# ---- failures, timeouts, result checks --------------------------------------


def test_tool_failure_keeps_its_kind_and_safe_message() -> None:
    def handler(c: ToolContext, a: Query) -> Echo:
        raise ToolFailure(ToolErrorKind.NOT_FOUND, "no such item")

    _, r = registry(read_spec(handler=handler)).run(
        state(), ToolCall("search_catalog", {"query": "x"})
    )
    assert (r.error, r.message) == (ToolErrorKind.NOT_FOUND, "no such item")
    assert r.for_llm() == {
        "tool": "search_catalog",
        "ok": False,
        "error": "not_found",
        "message": "no such item",
    }


def test_unexpected_exception_becomes_unavailable_without_leaking_its_text() -> None:
    def handler(c: ToolContext, a: Query) -> Echo:
        raise RuntimeError(f"db password=hunter2 email={PII}")

    _, r = registry(read_spec(handler=handler)).run(
        state(), ToolCall("search_catalog", {"query": "x"})
    )
    assert r.error is ToolErrorKind.UNAVAILABLE
    assert "hunter2" not in str(r) and PII not in str(r)


def test_slow_tool_times_out_and_turn_continues() -> None:
    release = threading.Event()

    def slow(c: ToolContext, a: Query) -> Echo:
        release.wait(5)
        return Echo()

    reg = registry(read_spec(handler=slow, timeout_seconds=0.1), effect_spec())
    try:
        t0 = time.monotonic()
        s, r = reg.run(
            state(Stage.LEAD_CAPTURE), ToolCall("search_catalog", {"query": "x"})
        )
        assert r.error is ToolErrorKind.TIMEOUT and time.monotonic() - t0 < 2
        s, r2 = reg.run(s, ToolCall("capture_lead", {"email": "a@b.c"}))
        assert r2.ok  # agli call chalti hai
    finally:
        release.set()
        reg.close()


def test_read_tool_without_session_factory_is_unavailable() -> None:
    reg = ToolRegistry([read_spec()])
    _, r = reg.run(state(), ToolCall("search_catalog", {"query": "x"}))
    assert r.error is ToolErrorKind.UNAVAILABLE


def test_wrong_output_type_and_oversized_output_rejected() -> None:
    wrong = read_spec(handler=lambda c, a: Big(blob="x"))
    _, r = registry(wrong).run(state(), ToolCall("search_catalog", {"query": "x"}))
    assert r.error is ToolErrorKind.INVALID_RESULT
    big = ToolSpec(
        **{
            **read_spec().__dict__,
            "output_model": Big,
            "handler": lambda c, a: Big(blob="x" * (MAX_RESULT_BYTES + 1)),
        }
    )
    _, r = registry(big).run(state(), ToolCall("search_catalog", {"query": "x"}))
    assert r.error is ToolErrorKind.INVALID_RESULT and "large" in (r.message or "")


# ---- audit-safe logging ------------------------------------------------------


def test_logs_have_no_args_or_output_values(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    reg = registry(read_spec(handler=lambda c, a: Echo(value=PII)), effect_spec())
    s = state(Stage.LEAD_CAPTURE)
    s, _ = reg.run(s, ToolCall("search_catalog", {"query": PII}))
    s, _ = reg.run(s, ToolCall("capture_lead", {"email": PII}))
    s, _ = reg.run(s, ToolCall("capture_lead", {"email": PII * 20}))
    s, _ = reg.run(s, ToolCall("nope", {"email": PII}))
    text = "\n".join(
        r.getMessage() + repr(r.__dict__)
        for r in caplog.records
        if r.name == "app.brain.tools"
    )
    assert "tool call tool=search_catalog ok=True" in text
    assert "error=invalid_args" in text and "error=not_found" in text
    assert PII not in text and "ravi" not in text
    assert str(s.tenant_id) in text  # tenant id (PII nahi) audit ke liye


def test_names_lists_registered_tools() -> None:
    assert registry(read_spec(), effect_spec()).names == {
        "search_catalog",
        "capture_lead",
    }
