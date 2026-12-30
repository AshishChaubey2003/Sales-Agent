"""LLM provider abstraction (R5-B)."""

from app.brain.llm.base import (
    LlmError,
    LlmErrorKind,
    LlmMessage,
    LlmProvider,
    LlmRequest,
    LlmResult,
)
from app.brain.llm.factory import build_provider
from app.brain.llm.fake import FakeProvider
from app.brain.llm.groq import GroqProvider

__all__ = [
    "FakeProvider",
    "GroqProvider",
    "LlmError",
    "LlmErrorKind",
    "LlmMessage",
    "LlmProvider",
    "LlmRequest",
    "LlmResult",
    "build_provider",
]
