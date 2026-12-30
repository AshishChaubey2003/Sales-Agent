"""Consent ki baat-cheet ka faisla (pure: na DB, na LLM call). Matcher `consent.py` hai.

Do raaste:
  * `resolve_pending`: pichla assistant message consent prompt tha → customer ka
    jawab sirf matcher parakhta hai. Is turn me LLM chalta hi nahi.
  * `after_planning`: LLM ke jawab ke baad, agar stage `lead_capture` hai: fixed consent
    text (LLM ka text nahi), ya (grant ho chuka to) LLM ko capture karne do.

Dono sirf `PlanResult` badalte hain; DB me kuch Tx C (effects.py) likhta hai.
"""

from dataclasses import dataclass, replace
from typing import Final

from app.brain import consent
from app.brain.consent import Decision
from app.brain.planning import PlanResult
from app.brain.stages import Intent, Stage
from app.brain.state import ConsentState, Effect, TurnState

PERM_CAPTURE: Final = "leads.capture"
DENIED_EVENT: Final = "lead.capture_denied"
CONSENT_TOOL: Final = "record_consent"
CAPTURE_TOOL: Final = "capture_lead"
HANDOFF_TOOL: Final = "request_human_handoff"


@dataclass(frozen=True)
class ConsentContext:
    """Is conversation ki halat, Tx A me padhi hui (koi plaintext nahi)."""

    prompt_seq: int | None = None  # pichla assistant message consent prompt tha
    ambiguous: int = 0
    has_grant: bool = False
    has_lead: bool = False


def _result(
    state: TurnState, reply: str, *, events: tuple[str, ...] = ()
) -> PlanResult:
    return PlanResult(state=state, reply=reply, security_events=events)


def _without(state: TurnState, *tools: str) -> TurnState:
    kept = tuple(e for e in state.effects if e.tool not in tools)
    return state.model_copy(update={"effects": kept})


def resolve_pending(
    state: TurnState,
    ctx: ConsentContext,
    *,
    text: str,
    customer_seq: int,
    can_capture: bool,
) -> PlanResult | None:
    """Pending prompt ka jawab. None = consent ka jawab nahi (normal planning)."""
    if ctx.prompt_seq is None or state.stage is not Stage.LEAD_CAPTURE:
        return None
    outcome = consent.resolve(
        text,
        prompt_seq=ctx.prompt_seq,
        message_seq=customer_seq,
        ambiguous_count=ctx.ambiguous,
    )
    if outcome.decision is Decision.STALE:
        return None
    if not can_capture:  # permission nahi: na grant, na details
        return _result(
            state.model_copy(update={"consent": ConsentState.NEGATIVE}),
            consent.NO_CAPTURE_REPLY,
            events=(DENIED_EVENT,),
        )
    if outcome.decision is Decision.GRANT:
        moved = state.with_intent(Intent.GIVE_CONSENT).model_copy(
            update={"consent": ConsentState.GRANTED}
        )
        effect = Effect(
            tool=CONSENT_TOOL,
            args={
                "prompt_seq": ctx.prompt_seq,
                "evidence_seq": customer_seq,
                "evidence": text,
            },
        )
        return _result(moved.with_effect(effect), consent.GRANT_REPLY)
    if outcome.decision is Decision.NEGATIVE:
        moved = state.with_intent(Intent.DECLINE_CONSENT).model_copy(
            update={"consent": ConsentState.NEGATIVE}
        )
        return _result(moved, consent.DECLINE_REPLY)
    asked_again = state.model_copy(update={"consent": ConsentState.AMBIGUOUS_ONCE})
    return _result(asked_again, consent.CLARIFY_REPLY)


def after_planning(
    planned: PlanResult,
    ctx: ConsentContext,
    *,
    can_capture: bool,
    previous_stage: Stage,
) -> PlanResult:
    """LLM ke jawab ke baad lead_capture stage par fixed consent / safe jawab lagao.

    give/decline_consent label sirf deterministic raaste se aate hain; LLM ke aise label
    ka stage par koi asar nahi (stage wahi rehta hai, intent `other`).
    """
    state = planned.state
    if state.intent in (Intent.GIVE_CONSENT, Intent.DECLINE_CONSENT):
        state = state.model_copy(
            update={"intent": Intent.OTHER, "stage": previous_stage}
        )
        planned = replace(planned, state=state)
    shared = any(e.tool == CAPTURE_TOOL for e in state.effects)
    if shared:
        planned = replace(planned, contact_shared=True)
    if planned.handoff_reason or state.stage is not Stage.LEAD_CAPTURE:
        return planned
    if any(e.tool == HANDOFF_TOOL for e in state.effects):
        return planned  # insaan ki maang sabse pehle
    stripped = _without(state, CAPTURE_TOOL, CONSENT_TOOL)
    if not can_capture:
        return _replace(planned, stripped, consent.NO_CAPTURE_REPLY, (DENIED_EVENT,))
    if ctx.has_lead:
        return _replace(planned, stripped, consent.ALREADY_CAPTURED_REPLY, ())
    if ctx.has_grant:
        return planned  # live grant hai: LLM capture_lead maang sakta hai
    prompted = stripped.model_copy(update={"consent": ConsentState.PROMPTED})
    return _replace(planned, prompted, consent.CONSENT_TEXT, ())


def _replace(
    planned: PlanResult, state: TurnState, reply: str, events: tuple[str, ...]
) -> PlanResult:
    return PlanResult(
        state=state,
        reply=reply,
        handoff_reason=None,
        tokens_in=planned.tokens_in,
        tokens_out=planned.tokens_out,
        llm_calls=planned.llm_calls,
        tool_results=planned.tool_results,
        security_events=events,
        contact_shared=planned.contact_shared,
    )
