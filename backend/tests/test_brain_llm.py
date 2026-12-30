"""Groq provider, fake provider, factory and settings: mocked transport only.

Koi asli network ya paid API nahi: httpx.MockTransport. Test key synthetic hai.
"""

import json
import logging
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.brain.llm import (
    FakeProvider,
    GroqProvider,
    LlmError,
    LlmErrorKind,
    LlmMessage,
    LlmRequest,
    build_provider,
)
from app.config import Settings

KEY = "test-only-credential"  # not a real key
MODEL = "test-model-x"
REQUEST = LlmRequest(
    messages=(
        LlmMessage("system", "be brief"),
        LlmMessage("user", "customer private words 9876543210"),
    )
)
OK_BODY = {
    "model": MODEL,
    "choices": [
        {"message": {"content": '{"intent":"greet"}'}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 11, "completion_tokens": 5},
}


def settings(**env: object) -> Settings:
    return Settings(_env_file=None, **env)  # pyright: ignore[reportCallIssue,reportArgumentType]


def provider(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    retries: int = 2,
    sleeps: list[float] | None = None,
) -> GroqProvider:
    record = sleeps if sleeps is not None else []
    return GroqProvider(
        api_key=SecretStr(KEY),
        model=MODEL,
        max_retries=retries,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=record.append,
        jitter=lambda: 0.5,
    )


def ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=OK_BODY)


def sequence(*responses: httpx.Response | Exception) -> Callable[..., httpx.Response]:
    items = list(responses)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        item = items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    handler.calls = calls  # type: ignore[attr-defined]
    return handler


# ---- successful response -------------------------------------------------


def test_success_parses_content_usage_and_model() -> None:
    result = provider(ok).complete(REQUEST)
    assert result.content == '{"intent":"greet"}'
    assert (result.model, result.tokens_in, result.tokens_out) == (MODEL, 11, 5)
    assert result.attempts == 1
    assert result.latency_ms >= 0


def test_request_shape_key_only_in_header_and_schema_sent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OK_BODY)

    schema = {"type": "object", "properties": {"intent": {"type": "string"}}}
    req = LlmRequest(messages=REQUEST.messages, json_schema=schema, schema_name="turn")
    provider(handler).complete(req)
    (request,) = seen
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in str(request.url)
    body = json.loads(request.content)
    assert KEY not in json.dumps(body)
    assert body["model"] == MODEL
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "turn", "schema": schema},
    }
    assert body["messages"][1] == {
        "role": "user",
        "content": "customer private words 9876543210",
    }


def test_no_response_format_without_schema() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OK_BODY)

    provider(handler).complete(REQUEST)
    assert "response_format" not in json.loads(seen[0].content)


def test_missing_usage_and_model_fall_back_safely() -> None:
    body = {
        "choices": [{"message": {"content": "hi"}}],
        "usage": {"prompt_tokens": True},
    }
    result = provider(lambda _: httpx.Response(200, json=body)).complete(REQUEST)
    assert (result.model, result.tokens_in, result.tokens_out) == (MODEL, 0, 0)


# ---- failures --------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_is_not_retried(status: int) -> None:
    handler = sequence(httpx.Response(status, text="bad key"))
    sleeps: list[float] = []
    with pytest.raises(LlmError) as info:
        provider(handler, sleeps=sleeps).complete(REQUEST)
    assert info.value.kind is LlmErrorKind.AUTH
    assert info.value.attempts == 1
    assert len(handler.calls) == 1  # type: ignore[attr-defined]
    assert sleeps == []


@pytest.mark.parametrize("status", [400, 404, 413, 422])
def test_other_4xx_is_bad_request_without_retry(status: int) -> None:
    handler = sequence(httpx.Response(status, text="nope"))
    with pytest.raises(LlmError) as info:
        provider(handler).complete(REQUEST)
    assert info.value.kind is LlmErrorKind.BAD_REQUEST
    assert len(handler.calls) == 1  # type: ignore[attr-defined]


def test_5xx_retries_then_succeeds() -> None:
    handler = sequence(
        httpx.Response(503), httpx.Response(500), httpx.Response(200, json=OK_BODY)
    )
    sleeps: list[float] = []
    result = provider(handler, sleeps=sleeps).complete(REQUEST)
    assert result.attempts == 3
    assert sleeps == [0.5, 1.0]  # base*2^(n-1) * (0.5 + 0.5)


def test_retries_are_capped_then_error_reports_attempts() -> None:
    handler = sequence(*[httpx.Response(502)] * 5)
    with pytest.raises(LlmError) as info:
        provider(handler, retries=2).complete(REQUEST)
    assert info.value.kind is LlmErrorKind.UNAVAILABLE
    assert info.value.attempts == 3
    assert len(handler.calls) == 3  # type: ignore[attr-defined]


def test_zero_retries_means_one_call() -> None:
    handler = sequence(httpx.Response(500))
    with pytest.raises(LlmError):
        provider(handler, retries=0).complete(REQUEST)
    assert len(handler.calls) == 1  # type: ignore[attr-defined]


def test_rate_limit_honours_retry_after_but_caps_it() -> None:
    handler = sequence(
        httpx.Response(429, headers={"retry-after": "3"}),
        httpx.Response(429, headers={"retry-after": "999"}),
        httpx.Response(429, headers={"retry-after": "soon"}),
    )
    sleeps: list[float] = []
    with pytest.raises(LlmError) as info:
        provider(handler, sleeps=sleeps).complete(REQUEST)
    assert info.value.kind is LlmErrorKind.RATE_LIMITED
    assert sleeps == [
        3.0,
        10.0,
    ]  # 999 -> cap 10; "soon" ignored (last attempt, no sleep)


@pytest.mark.parametrize("raw", ["-5", "nan"])
def test_bad_retry_after_values_use_backoff(raw: str) -> None:
    handler = sequence(
        httpx.Response(429, headers={"retry-after": raw}),
        httpx.Response(200, json=OK_BODY),
    )
    sleeps: list[float] = []
    provider(handler, sleeps=sleeps).complete(REQUEST)
    assert sleeps == [0.5]


def test_timeout_retries_then_fails_as_timeout() -> None:
    handler = sequence(*[httpx.ReadTimeout("slow")] * 3)
    with pytest.raises(LlmError) as info:
        provider(handler).complete(REQUEST)
    assert info.value.kind is LlmErrorKind.TIMEOUT
    assert info.value.attempts == 3


def test_network_error_is_unavailable_and_hides_details() -> None:
    handler = sequence(*[httpx.ConnectError(f"cannot reach https://x/?k={KEY}")] * 3)
    with pytest.raises(LlmError) as info:
        provider(handler).complete(REQUEST)
    assert info.value.kind is LlmErrorKind.UNAVAILABLE
    assert KEY not in str(info.value)


def test_timeout_then_success() -> None:
    handler = sequence(httpx.ConnectTimeout("t"), httpx.Response(200, json=OK_BODY))
    assert provider(handler).complete(REQUEST).attempts == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": "  "}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": 5}}]}),
        httpx.Response(200, json=[1, 2]),
        httpx.Response(200, content=b"x" * 1_000_001),
    ],
)
def test_malformed_success_body_is_invalid_response_without_retry(
    response: httpx.Response,
) -> None:
    handler = sequence(response)
    with pytest.raises(LlmError) as info:
        provider(handler).complete(REQUEST)
    assert info.value.kind is LlmErrorKind.INVALID_RESPONSE
    assert len(handler.calls) == 1  # type: ignore[attr-defined]


def test_truncated_structured_answer_is_invalid_but_plain_text_is_fine() -> None:
    body = {"choices": [{"message": {"content": '{"a":'}, "finish_reason": "length"}]}
    schema_req = LlmRequest(messages=REQUEST.messages, json_schema={"type": "object"})
    with pytest.raises(LlmError) as info:
        provider(lambda _: httpx.Response(200, json=body)).complete(schema_req)
    assert info.value.kind is LlmErrorKind.INVALID_RESPONSE
    assert provider(lambda _: httpx.Response(200, json=body)).complete(REQUEST).content


def test_redirects_are_not_followed_and_key_stays_on_the_allowed_host() -> None:
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://evil.example/steal"})

    real = GroqProvider(
        api_key=SecretStr(KEY),
        model=MODEL,
        client=None,
        max_retries=0,
    )
    real.close()  # constructor default client: trust_env off, no redirects
    assert real._client.follow_redirects is False  # noqa: SLF001
    assert real._client.trust_env is False  # noqa: SLF001
    with pytest.raises(LlmError) as info:
        provider(handler).complete(REQUEST)
    assert info.value.kind is LlmErrorKind.BAD_REQUEST
    assert hosts == ["api.groq.com"]


# ---- constructor / configuration ------------------------------------------


@pytest.mark.parametrize(("key", "model"), [("", MODEL), (KEY, ""), ("", "")])
def test_provider_refuses_empty_key_or_model(key: str, model: str) -> None:
    with pytest.raises(LlmError) as info:
        GroqProvider(api_key=SecretStr(key), model=model)
    assert info.value.kind is LlmErrorKind.NOT_CONFIGURED


@pytest.mark.parametrize(
    "url",
    [
        "http://api.groq.com/openai/v1",
        "https://evil.example/openai/v1",
        "https://api.groq.com.evil.example/v1",
        "https://user:pw@api.groq.com/v1",
        "ftp://api.groq.com",
    ],
)
def test_provider_and_settings_reject_other_hosts(url: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        GroqProvider(api_key=SecretStr(KEY), model=MODEL, base_url=url)
    with pytest.raises(ValidationError):
        settings(groq_base_url=url)


def test_settings_defaults_have_no_model_and_no_key() -> None:
    s = settings()
    assert s.groq_model is None
    assert s.groq_api_key is None
    assert s.llm_provider == "groq"
    assert (s.llm_timeout_seconds, s.llm_max_retries) == (20.0, 2)
    assert s.groq_base_url == "https://api.groq.com/openai/v1"


def test_blank_env_values_count_as_missing_and_key_is_masked() -> None:
    s = settings(groq_api_key="  ", groq_model="  ")
    assert s.groq_api_key is None
    assert s.groq_model is None
    s = settings(
        groq_api_key=KEY,
        groq_model=f" {MODEL} ",
        groq_base_url="https://api.groq.com/openai/v1/",
    )
    assert s.groq_model == MODEL
    assert s.groq_base_url.endswith("/v1")
    assert KEY not in repr(s) and KEY not in str(s)


@pytest.mark.parametrize(
    "bad",
    [
        {"llm_timeout_seconds": 0},
        {"llm_timeout_seconds": 500},
        {"llm_max_retries": -1},
        {"llm_max_retries": 9},
        {"llm_provider": "openai"},
    ],
)
def test_settings_reject_bad_limits(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        settings(**bad)


def test_settings_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setenv("GROQ_MODEL", MODEL)
    s = settings()
    assert s.groq_model == MODEL
    assert s.groq_api_key is not None and s.groq_api_key.get_secret_value() == KEY


# ---- factory ---------------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [{}, {"groq_api_key": KEY}, {"groq_model": MODEL}],
)
def test_factory_not_configured_when_key_or_model_missing(
    env: dict[str, object],
) -> None:
    with pytest.raises(LlmError) as info:
        build_provider(settings(**env))
    assert info.value.kind is LlmErrorKind.NOT_CONFIGURED
    assert KEY not in str(info.value)


def test_factory_builds_groq_with_injected_client() -> None:
    p = build_provider(
        settings(groq_api_key=KEY, groq_model=MODEL),
        client=httpx.Client(transport=httpx.MockTransport(ok)),
    )
    assert isinstance(p, GroqProvider)
    assert p.complete(REQUEST).content


def test_factory_fake_allowed_outside_production_only() -> None:
    assert isinstance(build_provider(settings(llm_provider="fake")), FakeProvider)
    with pytest.raises(LlmError) as info:
        build_provider(settings(llm_provider="fake", app_env="production"))
    assert info.value.kind is LlmErrorKind.NOT_CONFIGURED


# ---- fake provider ---------------------------------------------------------


def test_fake_provider_scripted_answers_errors_and_recording() -> None:
    fake = FakeProvider(["one", LlmError(LlmErrorKind.TIMEOUT)])
    assert fake.complete(REQUEST).content == "one"
    with pytest.raises(LlmError) as info:
        fake.complete(REQUEST)
    assert info.value.kind is LlmErrorKind.TIMEOUT
    assert fake.complete(REQUEST).content == "{}"  # script khatam: default
    assert len(fake.requests) == 3


# ---- safe logging ----------------------------------------------------------


def test_logs_never_contain_key_prompt_or_response(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    provider(sequence(httpx.Response(503), httpx.Response(200, json=OK_BODY))).complete(
        REQUEST
    )
    with pytest.raises(LlmError):
        provider(sequence(httpx.Response(401, text=f"key {KEY} invalid"))).complete(
            REQUEST
        )
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "llm retry" in text and "llm call ok" in text and "llm call failed" in text
    for secret in (KEY, "9876543210", "customer private", "greet", "be brief"):
        assert secret not in text
    for record in caplog.records:
        assert KEY not in repr(record.__dict__)


def test_groq_key_is_in_the_log_redaction_list(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import main
    from app.database.dependencies import get_settings

    monkeypatch.setattr(
        main, "get_settings", lambda: settings(groq_api_key=KEY), raising=True
    )
    monkeypatch.setattr(get_settings, "cache_clear", lambda: None, raising=False)
    assert KEY in main._secret_values()  # noqa: SLF001
