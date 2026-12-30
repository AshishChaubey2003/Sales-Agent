"""LLM provider ka saanjha rasta: request/result types, errors aur Protocol.

Brain sirf `LlmProvider` jaanta hai. Groq ya fake, dono isi shakl me jawab dete hain,
isliye tests me paid API kabhi nahi lagti. Error me kabhi key, prompt ya customer ka
text nahi hota (sirf `kind` aur ek chhota safe message).
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant"]


class LlmErrorKind(StrEnum):
    NOT_CONFIGURED = "not_configured"  # key/model nahi: API 503
    AUTH = "auth"  # 401/403: key galat
    RATE_LIMITED = "rate_limited"  # 429 retries ke baad
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"  # 5xx ya network
    BAD_REQUEST = "bad_request"  # 4xx: hamari galti, retry bekar
    INVALID_RESPONSE = "invalid_response"  # jawab ka shakl galat


# Inpar dobara koshish karna theek hai (baaki par nahi).
RETRYABLE: frozenset[LlmErrorKind] = frozenset(
    {LlmErrorKind.RATE_LIMITED, LlmErrorKind.TIMEOUT, LlmErrorKind.UNAVAILABLE}
)


class LlmError(Exception):
    """Provider ki koi bhi nakami. `str(error)` log/response me jaana safe hai."""

    def __init__(
        self, kind: LlmErrorKind, message: str | None = None, *, attempts: int = 0
    ) -> None:
        super().__init__(message or kind.value)
        self.kind = kind
        self.attempts = attempts


@dataclass(frozen=True)
class LlmMessage:
    role: Role
    content: str


@dataclass(frozen=True)
class LlmRequest:
    messages: tuple[LlmMessage, ...]
    # Structured jawab ke liye JSON schema (OpenAI-compatible json_schema format).
    json_schema: dict[str, Any] | None = None
    schema_name: str = "response"
    max_tokens: int = 800
    temperature: float = 0.2


@dataclass(frozen=True)
class LlmResult:
    content: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    attempts: int = 1
    meta: dict[str, Any] = field(default_factory=dict)


class LlmProvider(Protocol):
    name: str

    def complete(self, request: LlmRequest) -> LlmResult: ...
