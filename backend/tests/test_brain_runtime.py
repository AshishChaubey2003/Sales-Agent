"""R5-E3: brain runtime factory. DB/Redis/network nahi: sirf config + key file."""

import base64
import json
import logging
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.brain.errors import BrainNotConfigured
from app.brain.llm import FakeProvider
from app.brain.runtime import (
    BrainRuntime,
    build_runtime,
    missing_settings,
    start_runtime,
)
from app.config import Settings

SECRET = "gsk_" + "x" * 30  # test-only dummy


def settings(**env: Any) -> Settings:
    return Settings(_env_file=None, **env)  # pyright: ignore[reportCallIssue,reportArgumentType]


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    def mat() -> str:
        return base64.b64encode(os.urandom(32)).decode()

    doc = {
        "version": 1,
        "keys": {"current": "d1", "items": {"d1": {"material": mat()}}},
        "index_root": {"current": "i1", "items": {"i1": {"material": mat()}}},
    }
    path = tmp_path / "keys.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def full(key_file: Path, **over: Any) -> Settings:
    base: dict[str, Any] = {
        "data_keys_file": key_file,
        "groq_api_key": SECRET,
        "groq_model": "some-model",
    }
    return settings(**{**base, **over})


class Factory:
    """Session factory ki jagah: koi connection nahi banta; ginti rakhta hai."""

    calls = 0

    def __call__(self) -> Any:
        Factory.calls += 1
        raise AssertionError("no DB access expected")


def provider_of(_: Any = None) -> Any:
    return lambda: Factory()


def test_missing_settings_lists_names_only(key_file: Path) -> None:
    assert missing_settings(settings()) == [
        "DATA_KEYS_FILE",
        "GROQ_API_KEY",
        "GROQ_MODEL",
    ]
    assert missing_settings(full(key_file)) == []
    assert missing_settings(full(key_file, groq_model=None)) == ["GROQ_MODEL"]
    # fake provider ko Groq key/model nahi chahiye, key file phir bhi chahiye
    assert missing_settings(settings(llm_provider="fake")) == ["DATA_KEYS_FILE"]


@pytest.mark.parametrize("drop", ["data_keys_file", "groq_api_key", "groq_model"])
def test_unconfigured_never_builds_or_touches_db(key_file: Path, drop: str) -> None:
    cfg = full(key_file, **{drop: None})
    built: list[int] = []

    def factory_provider() -> Any:
        built.append(1)
        return Factory()

    with pytest.raises(BrainNotConfigured) as caught:
        build_runtime(cfg, factory_provider)
    assert built == []  # engine/factory tak nahi pahunche
    assert SECRET not in str(caught.value)
    assert start_runtime(cfg, factory_provider) is None


def test_unusable_key_file_is_not_configured_without_leaking_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad = tmp_path / "secret-location" / "keys.json"
    caplog.set_level(logging.DEBUG)
    cfg = full(bad)
    assert start_runtime(cfg, provider_of()) is None
    text = caplog.text + " ".join(r.getMessage() for r in caplog.records)
    assert "secret-location" not in text and SECRET not in text
    with pytest.raises(BrainNotConfigured):
        build_runtime(cfg, provider_of())


def test_fake_provider_refused_in_production(key_file: Path) -> None:
    cfg = full(key_file, llm_provider="fake", app_env="production")
    with pytest.raises(BrainNotConfigured):
        build_runtime(cfg, provider_of())
    assert start_runtime(cfg, provider_of()) is None
    # injected provider bhi production me mana
    ok = full(key_file, app_env="production")
    with pytest.raises(BrainNotConfigured):
        build_runtime(ok, provider_of(), provider=FakeProvider())


def test_builds_without_any_groq_call_and_closes_everything(key_file: Path) -> None:
    requests: list[httpx.Request] = []
    closed: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    runtime = build_runtime(full(key_file), provider_of(), http_client=client)
    assert isinstance(runtime, BrainRuntime)
    assert runtime.provider.name == "groq"
    assert requests == []  # startup par koi network call nahi
    assert Factory.calls == 0  # DB bhi nahi
    runtime.close()
    assert client.is_closed  # provider ka HTTP client band
    del closed


def test_fake_provider_allowed_outside_production(key_file: Path) -> None:
    runtime = build_runtime(
        full(key_file, llm_provider="fake"), provider_of(), provider=None
    )
    assert runtime.provider.name == "fake"
    runtime.close()


def test_close_tolerates_provider_without_close(key_file: Path) -> None:
    runtime = build_runtime(full(key_file), provider_of(), provider=FakeProvider())
    runtime.close()  # FakeProvider me close nahi: chalna chahiye


def test_unexpected_startup_error_is_swallowed_and_logged_by_type(
    key_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def boom() -> Any:
        raise RuntimeError(SECRET)

    caplog.set_level(logging.DEBUG)
    assert start_runtime(full(key_file), boom) is None
    assert SECRET not in caplog.text
    assert "RuntimeError" in caplog.text


def test_app_lifespan_starts_none_when_unconfigured_and_closes_on_shutdown(
    monkeypatch: pytest.MonkeyPatch, key_file: Path
) -> None:
    import app.main as main

    monkeypatch.setattr(main, "get_settings", lambda: settings())
    with TestClient(main.app):
        assert main.app.state.brain_runtime is None
    # configured: runtime banta hai, shutdown par close hota hai
    closed: list[bool] = []
    monkeypatch.setattr(main, "get_settings", lambda: full(key_file))
    monkeypatch.setattr(main, "get_session_factory", provider_of())
    real = main.start_runtime

    def spy(cfg: Settings, fp: Any) -> BrainRuntime | None:
        runtime = real(cfg, fp)
        assert runtime is not None
        original = runtime.close
        runtime.close = lambda: (closed.append(True), original())[1]  # type: ignore[method-assign]
        return runtime

    monkeypatch.setattr(main, "start_runtime", spy)
    with TestClient(main.app):
        assert main.app.state.brain_runtime is not None
    assert closed == [True] and main.app.state.brain_runtime is None


def test_no_runtime_at_import_time() -> None:
    import app.main as main

    app: FastAPI = main.app
    # import se runtime nahi banta (state me attribute ya None, kabhi object nahi)
    assert getattr(app.state, "brain_runtime", None) is None
