"""Tool execution ke typed result aur error. Message hamesha safe (PII/secret nahi)."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.brain.stages import Stage


class ToolErrorKind(StrEnum):
    NOT_FOUND = "not_found"  # tool ya data nahi mila
    NOT_PERMITTED = "not_permitted"  # user ke paas permission nahi
    NOT_ALLOWED_IN_STAGE = "not_allowed_in_stage"
    INVALID_ARGS = "invalid_args"
    INVALID_RESULT = "invalid_result"  # handler ka output model/size se bahar
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    BUDGET_EXHAUSTED = "budget_exhausted"


class ToolFailure(Exception):
    """Handler jaan-boojh kar typed error de sake (jaise data nahi mila).

    `message` safe hona chahiye: wahi LLM aur logs tak ja sakta hai.
    """

    def __init__(self, kind: ToolErrorKind, message: str = "") -> None:
        super().__init__(message or kind.value)
        self.kind = kind
        self.message = message or kind.value


@dataclass(frozen=True)
class ToolCall:
    """LLM ki maangi hui call. Sirf naam aur args; koi id ya tenant nahi."""

    name: str
    args: Any = None


@dataclass(frozen=True)
class ToolResult:
    tool: str
    ok: bool
    data: dict[str, Any] | None = None
    error: ToolErrorKind | None = None
    message: str | None = None
    duration_ms: int = 0

    def for_llm(self) -> dict[str, Any]:
        """LLM ko dikhne wala roop: data ya (error, message). Kuch aur nahi."""
        if self.ok:
            return {"tool": self.tool, "ok": True, "data": self.data}
        return {
            "tool": self.tool,
            "ok": False,
            "error": self.error.value if self.error else None,
            "message": self.message,
        }


@dataclass(frozen=True)
class ToolContext:
    """Handler ko milne wala context. Sab kuch server se; LLM kuch nahi bharta.

    `session` sirf READ tools ko milta hai, aur tenant already set hota hai.
    EFFECT tools ko `session=None`: wo database nahi chhu sakte.
    """

    tenant_id: UUID
    conversation_id: UUID
    user_id: UUID
    stage: Stage
    session: Session | None = None
