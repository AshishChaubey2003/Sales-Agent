"""Groq (OpenAI-compatible chat completions) provider, httpx par.

Suraksha:
- Key sirf `Authorization` header me jaati hai; kabhi log, error ya response me nahi.
- Host allow-list: sirf https://api.groq.com. `trust_env=False` (proxy env se nahi),
  redirect follow nahi hote (key doosre host par na jaye).
- Retry sirf 429/5xx/timeout/network par, jitter ke saath; `Retry-After` maana jata
  hai par 10 s se zyada nahi. 401/403 aur baaki 4xx par retry nahi.
- Log me sirf provider, model, status/kind, attempt, latency, token counts. Prompt
  ya customer ka text kabhi nahi.
"""

import logging
import random
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import SecretStr

from app.brain.llm.base import (
    RETRYABLE,
    LlmError,
    LlmErrorKind,
    LlmRequest,
    LlmResult,
)

logger = logging.getLogger("app.brain.llm")

ALLOWED_HOST = "api.groq.com"
RETRY_AFTER_CAP_SECONDS = 10.0
BACKOFF_BASE_SECONDS = 0.5
BACKOFF_CAP_SECONDS = 4.0
MAX_RESPONSE_BYTES = 1_000_000


def _check_base_url(base_url: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or parsed.hostname != ALLOWED_HOST:
        raise ValueError(f"LLM base URL must be https://{ALLOWED_HOST}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("LLM base URL must not contain credentials or a query")
    return base_url.rstrip("/")


def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:  # HTTP-date form: ignore, normal backoff use hoga
        return None
    if seconds != seconds or seconds < 0:  # NaN ya negative
        return None
    return min(seconds, RETRY_AFTER_CAP_SECONDS)


class GroqProvider:
    name = "groq"

    def __init__(  # noqa: PLR0913
        self,
        *,
        api_key: SecretStr,
        model: str,
        base_url: str = "https://api.groq.com/openai/v1",
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        if not api_key.get_secret_value() or not model:
            raise LlmError(LlmErrorKind.NOT_CONFIGURED, "Groq key or model is missing")
        self._key = api_key
        self.model = model
        self._url = _check_base_url(base_url) + "/chat/completions"
        self._max_retries = max_retries
        self._sleep = sleep
        self._jitter = jitter
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            trust_env=False,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def _payload(self, request: LlmRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": m.role, "content": m.content} for m in request.messages
            ],
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if request.json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema_name,
                    "schema": request.json_schema,
                },
            }
        return payload

    def complete(self, request: LlmRequest) -> LlmResult:
        payload = self._payload(request)
        started = time.monotonic()
        attempts = 0
        while True:
            attempts += 1
            retry_after: float | None = None
            try:
                response = self._client.post(
                    self._url,
                    json=payload,
                    headers={"Authorization": f"Bearer {self._key.get_secret_value()}"},
                )
            except httpx.TimeoutException:
                kind = LlmErrorKind.TIMEOUT
            except (
                httpx.HTTPError
            ):  # connect/read/protocol: message me URL/key ho sakta
                kind = LlmErrorKind.UNAVAILABLE
            else:
                if response.status_code == httpx.codes.OK:
                    result = self._parse(response, request, started, attempts)
                    logger.info(
                        "llm call ok provider=groq model=%s attempts=%d "
                        "latency_ms=%d tokens_in=%d tokens_out=%d",
                        result.model,
                        attempts,
                        result.latency_ms,
                        result.tokens_in,
                        result.tokens_out,
                    )
                    return result
                kind = self._kind_for_status(response.status_code)
                retry_after = _retry_after_seconds(response)
            if kind not in RETRYABLE or attempts > self._max_retries:
                logger.warning(
                    "llm call failed provider=groq model=%s kind=%s attempts=%d",
                    self.model,
                    kind.value,
                    attempts,
                )
                raise LlmError(kind, attempts=attempts)
            delay = self._delay(attempts, retry_after)
            logger.warning(
                "llm retry provider=groq model=%s kind=%s attempt=%d delay_s=%.2f",
                self.model,
                kind.value,
                attempts,
                delay,
            )
            self._sleep(delay)

    def _delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return retry_after
        backoff = min(BACKOFF_BASE_SECONDS * 2 ** (attempt - 1), BACKOFF_CAP_SECONDS)
        return backoff * (0.5 + self._jitter())

    @staticmethod
    def _kind_for_status(status: int) -> LlmErrorKind:
        if status in (401, 403):
            return LlmErrorKind.AUTH
        if status == httpx.codes.TOO_MANY_REQUESTS:
            return LlmErrorKind.RATE_LIMITED
        if status >= 500:
            return LlmErrorKind.UNAVAILABLE
        return LlmErrorKind.BAD_REQUEST

    def _parse(
        self,
        response: httpx.Response,
        request: LlmRequest,
        started: float,
        attempts: int,
    ) -> LlmResult:
        invalid = LlmError(LlmErrorKind.INVALID_RESPONSE, attempts=attempts)
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise invalid
        try:
            body = response.json()
            choice = body["choices"][0]
            content = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise invalid from None
        if not isinstance(content, str) or not content.strip():
            raise invalid
        # Kata hua JSON schema-jawab bekar hai.
        if request.json_schema is not None and choice.get("finish_reason") == "length":
            raise invalid
        usage = body.get("usage") if isinstance(body, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        return LlmResult(
            content=content,
            model=str(body.get("model") or self.model),
            tokens_in=_count(usage.get("prompt_tokens")),
            tokens_out=_count(usage.get("completion_tokens")),
            latency_ms=int((time.monotonic() - started) * 1000),
            attempts=attempts,
        )


def _count(value: object) -> int:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else 0
    )
