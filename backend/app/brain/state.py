"""TurnState: ek turn ki poori halat, badli nahi jaa sakti (frozen).

Har badlav naya object deta hai. Yahan sirf wo hai jo is step me chahiye; evidence,
effects aur LLM meta aage ke steps me jud-ege. Decrypted text yahan nahi rakha jaata.
"""

from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.brain import stages
from app.brain.stages import Intent, Stage


class ConsentState(StrEnum):
    NONE = "none"
    PROMPTED = "prompted"
    GRANTED = "granted"
    NEGATIVE = "negative"
    AMBIGUOUS_ONCE = "ambiguous_once"


class Facts(BaseModel):
    """Jo customer ne bataya; known fact dobara nahi poochna (policy)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    interest: str | None = Field(default=None, max_length=200)
    budget_band: str | None = Field(default=None, max_length=50)
    timeline_band: str | None = Field(default=None, max_length=50)
    contact_offered: bool = False


class Effect(BaseModel):
    """Ek sochi hui kaarwai (consent/lead/handoff). Turn ke aakhir me hi lagu hogi."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str
    args: dict[str, Any]


class BudgetExhausted(Exception):
    """Tool call ya round ki hadd (S-12) paar."""


class TurnState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    conversation_id: UUID
    user_id: UUID
    permissions: frozenset[str] = frozenset()
    stage: Stage = Stage.GREETING
    intent: Intent = Intent.OTHER
    facts: Facts = Facts()
    consent: ConsentState = ConsentState.NONE
    objection_count: int = Field(default=0, ge=0)
    tool_calls_used: int = Field(default=0, ge=0)
    rounds_used: int = Field(default=0, ge=0)
    effects: tuple[Effect, ...] = ()

    def with_effect(self, effect: Effect) -> "TurnState":
        """Effect jodo; wahi tool + wahi args dobara aaye to dobara nahi jodta."""
        if effect in self.effects:
            return self
        return self.model_copy(update={"effects": (*self.effects, effect)})

    def with_intent(self, intent: Intent) -> "TurnState":
        """Intent set karo aur table ke hisaab se agle stage par jao."""
        count = self.objection_count + (1 if intent is Intent.OBJECT else 0)
        return self.model_copy(
            update={
                "intent": intent,
                "stage": stages.advance(self.stage, intent),
                "objection_count": count,
            }
        )

    @property
    def offer_handoff(self) -> bool:
        return stages.should_offer_handoff(self.objection_count)

    @property
    def is_terminal(self) -> bool:
        return self.stage in stages.TERMINAL_STAGES

    def can_use_tool(self, name: str) -> bool:
        return (
            name in stages.allowed_tools(self.stage)
            and self.tool_calls_used < stages.MAX_TOOL_CALLS_PER_TURN
        )

    def after_tool_call(self) -> "TurnState":
        if self.tool_calls_used >= stages.MAX_TOOL_CALLS_PER_TURN:
            raise BudgetExhausted("tool call limit reached")
        return self.model_copy(update={"tool_calls_used": self.tool_calls_used + 1})

    def after_round(self) -> "TurnState":
        if self.rounds_used >= stages.max_rounds(self.stage):
            raise BudgetExhausted("tool round limit reached")
        return self.model_copy(update={"rounds_used": self.rounds_used + 1})
