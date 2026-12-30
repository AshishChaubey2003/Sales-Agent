"""Tool registry: ek hi jagah jahan LLM ki har tool call jaanchi aur chalayi jaati hai.

Har call ke order (pehla fail hote hi ruk jata hai):
  1. budget (4 calls / turn)       2. tool registered hai?
  3. stage me allowed hai?          4. user ke paas permission hai?
  5. args pydantic se validate      6. chalao (timeout ke saath)
  7. output model aur size jaancho  8. effect tool ho to pending effect jodo

Tenant, conversation aur user kabhi LLM ke args se nahi aate: `TurnState` se aate
hain, aur argument models me ye naam allowed hi nahi. READ tool apni chhoti
transaction me chalta hai jahan `set_tenant` + statement_timeout lag chuka hota hai
(forced RLS). EFFECT tool ko database milta hi nahi.

Logs me sirf tool ka naam, nateeja, error kind, time aur tenant id; args ya output ki
koi value nahi (PII/secret). Ek call = ek budget unit, chahe wo fail ho jaye, taaki
galat calls ka loop bhi 4 par ruke.
"""

import contextvars
import json
import logging
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.brain import stages
from app.brain.state import BudgetExhausted, Effect, TurnState
from app.brain.tools.catalog import CATALOG, FORBIDDEN_ARG_NAMES, ToolKind
from app.brain.tools.types import (
    ToolCall,
    ToolContext,
    ToolErrorKind,
    ToolFailure,
    ToolResult,
)
from app.database.tenant_context import set_tenant

logger = logging.getLogger("app.brain.tools")

DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_RESULT_BYTES = 16_000
_QUERY_CANCELED = "QueryCanceled"

Handler = Callable[[ToolContext, Any], BaseModel]
SessionFactory = Callable[[], Session]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Handler
    permission: str
    kind: ToolKind
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


def _check_spec(spec: ToolSpec) -> None:
    approved = CATALOG.get(spec.name)
    if approved is None:
        raise ValueError(f"tool {spec.name!r} is not an approved tool")
    if (spec.permission, spec.kind) != approved:
        raise ValueError(f"tool {spec.name!r} must use {approved[0]} / {approved[1]}")
    config = spec.input_model.model_config
    if config.get("extra") != "forbid":
        raise ValueError(f"{spec.name}: input model must set extra='forbid'")
    banned = FORBIDDEN_ARG_NAMES & set(spec.input_model.model_fields)
    if banned:
        raise ValueError(f"{spec.name}: LLM must not supply {sorted(banned)}")
    if not 0 < spec.timeout_seconds <= 30:
        raise ValueError(f"{spec.name}: timeout must be in (0, 30] seconds")


def _arg_error(error: ValidationError) -> str:
    # Sirf field ka path aur error type; `input` (customer ki value) kabhi nahi.
    parts = sorted(
        {
            f"{'.'.join(map(str, e['loc'])) or 'args'}: {e['type']}"
            for e in error.errors()
        }
    )
    return "invalid arguments: " + "; ".join(parts[:5])


class ToolRegistry:
    def __init__(
        self,
        specs: Sequence[ToolSpec] = (),
        *,
        session_factory: SessionFactory | None = None,
        max_workers: int = 8,
    ) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._session_factory = session_factory
        self._pool = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="brain-tool"
        )
        for spec in specs:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        _check_spec(spec)
        if spec.name in self._specs:
            raise ValueError(f"tool {spec.name!r} is already registered")
        self._specs[spec.name] = spec

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._specs)

    # ---- LLM ko kya dikhe ---------------------------------------------------
    def describe(self, state: TurnState) -> list[dict[str, Any]]:
        """Is stage me, is user ke liye jo tools chal sakte hain, unka schema."""
        allowed = stages.allowed_tools(state.stage)
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.input_model.model_json_schema(),
            }
            for spec in sorted(self._specs.values(), key=lambda s: s.name)
            if spec.name in allowed and spec.permission in state.permissions
        ]

    # ---- chalana ------------------------------------------------------------
    def run_round(
        self, state: TurnState, calls: Sequence[ToolCall]
    ) -> tuple[TurnState, list[ToolResult]]:
        """LLM ka ek round: pehle round budget, phir har call order me.

        Round ki hadd (2) paar ho to koi call nahi chalti; state wahi rehti hai.
        """
        try:
            state = state.after_round()
        except BudgetExhausted:
            return state, [
                self._refuse(c.name, ToolErrorKind.BUDGET_EXHAUSTED, "round limit")
                for c in calls
            ]
        results: list[ToolResult] = []
        for call in calls:
            state, result = self.run(state, call)
            results.append(result)
        return state, results

    def run(self, state: TurnState, call: ToolCall) -> tuple[TurnState, ToolResult]:
        started = time.monotonic()
        if state.tool_calls_used >= stages.MAX_TOOL_CALLS_PER_TURN:
            result = self._refuse(
                call.name, ToolErrorKind.BUDGET_EXHAUSTED, "tool call limit"
            )
            self._log(state, result)
            return state, result
        state = state.after_tool_call()  # galat call bhi budget kharch karti hai
        result, effect = self._execute(state, call, started)
        self._log(state, result)
        if effect is not None:
            state = state.with_effect(effect)
        return state, result

    def _execute(
        self, state: TurnState, call: ToolCall, started: float
    ) -> tuple[ToolResult, Effect | None]:
        def fail(kind: ToolErrorKind, message: str) -> tuple[ToolResult, None]:
            return self._refuse(call.name, kind, message, started), None

        spec = self._specs.get(call.name)
        if spec is None:
            return fail(ToolErrorKind.NOT_FOUND, "unknown tool")
        if call.name not in stages.allowed_tools(state.stage):
            return fail(
                ToolErrorKind.NOT_ALLOWED_IN_STAGE, "tool not available at this stage"
            )
        if spec.permission not in state.permissions:
            return fail(ToolErrorKind.NOT_PERMITTED, "permission denied")
        if not isinstance(call.args, dict):
            return fail(
                ToolErrorKind.INVALID_ARGS, "invalid arguments: args: not_an_object"
            )
        try:
            args = spec.input_model.model_validate(call.args)
        except ValidationError as error:
            return fail(ToolErrorKind.INVALID_ARGS, _arg_error(error))
        context = ToolContext(
            tenant_id=state.tenant_id,
            conversation_id=state.conversation_id,
            user_id=state.user_id,
            stage=state.stage,
        )
        try:
            output = self._run_with_timeout(spec, context, args)
        except ToolFailure as failure:
            return fail(failure.kind, failure.message)
        except FutureTimeout:
            return fail(ToolErrorKind.TIMEOUT, "tool timed out")
        except DBAPIError as error:
            if type(error.orig).__name__ == _QUERY_CANCELED:
                return fail(ToolErrorKind.TIMEOUT, "tool timed out")
            return fail(ToolErrorKind.UNAVAILABLE, "tool failed")
        except Exception:  # noqa: BLE001  (message me PII ho sakta hai: sirf type log hota hai)
            return fail(ToolErrorKind.UNAVAILABLE, "tool failed")
        if not isinstance(output, spec.output_model):
            return fail(
                ToolErrorKind.INVALID_RESULT, "tool returned an unexpected result"
            )
        data = output.model_dump(mode="json")
        if len(json.dumps(data, default=str)) > MAX_RESULT_BYTES:
            return fail(ToolErrorKind.INVALID_RESULT, "tool result too large")
        result = ToolResult(
            tool=spec.name, ok=True, data=data, duration_ms=_ms(started)
        )
        effect = None
        if spec.kind is ToolKind.EFFECT:
            effect = Effect(tool=spec.name, args=args.model_dump(mode="json"))
        return result, effect

    def _run_with_timeout(
        self, spec: ToolSpec, context: ToolContext, args: BaseModel
    ) -> BaseModel:
        run = contextvars.copy_context().run
        future = self._pool.submit(run, self._call_handler, spec, context, args)
        try:
            return future.result(timeout=spec.timeout_seconds)
        except FutureTimeout:
            future.cancel()  # chal chuka ho to thread khatam hone par khud chhootega
            raise

    def _call_handler(
        self, spec: ToolSpec, context: ToolContext, args: BaseModel
    ) -> BaseModel:
        if spec.kind is ToolKind.EFFECT:
            return spec.handler(context, args)
        if self._session_factory is None:
            raise ToolFailure(ToolErrorKind.UNAVAILABLE, "database not available")
        with self._session_factory() as session, session.begin():
            set_tenant(session, context.tenant_id)
            session.execute(
                text("SELECT set_config('statement_timeout', :ms, true)"),
                {"ms": str(int(spec.timeout_seconds * 800))},  # DB pehle rukta hai
            )
            return spec.handler(replace(context, session=session), args)

    @staticmethod
    def _refuse(
        tool: str, kind: ToolErrorKind, message: str, started: float | None = None
    ) -> ToolResult:
        return ToolResult(
            tool=tool,
            ok=False,
            error=kind,
            message=message,
            duration_ms=_ms(started) if started is not None else 0,
        )

    @staticmethod
    def _log(state: TurnState, result: ToolResult) -> None:
        logger.info(
            "tool call tool=%s ok=%s error=%s duration_ms=%d calls_used=%d",
            result.tool[:64],
            result.ok,
            result.error.value if result.error else "-",
            result.duration_ms,
            state.tool_calls_used,
            extra={"tenant_id": str(state.tenant_id)},
        )


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
