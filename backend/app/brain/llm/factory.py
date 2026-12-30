"""Settings se provider banata hai. Key ya model na ho to NOT_CONFIGURED (API: 503)."""

import httpx

from app.brain.llm.base import LlmError, LlmErrorKind, LlmProvider
from app.brain.llm.fake import FakeProvider
from app.brain.llm.groq import GroqProvider
from app.config import Settings


def build_provider(
    settings: Settings, *, client: httpx.Client | None = None
) -> LlmProvider:
    if settings.llm_provider == "fake":
        if settings.app_env.lower() == "production":
            raise LlmError(
                LlmErrorKind.NOT_CONFIGURED, "fake LLM provider is not allowed here"
            )
        return FakeProvider()
    if settings.groq_api_key is None or settings.groq_model is None:
        raise LlmError(
            LlmErrorKind.NOT_CONFIGURED, "GROQ_API_KEY and GROQ_MODEL must be set"
        )
    return GroqProvider(
        api_key=settings.groq_api_key,
        model=settings.groq_model,
        base_url=settings.groq_base_url,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
        client=client,
    )
