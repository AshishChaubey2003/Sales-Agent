"""P2-11: hadd ke niyam jinhe chalte Redis ki zaroorat nahi."""

import logging
import socket
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from redis import Redis
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.auth import authorization
from app.auth.dependencies import get_token_verifier
from app.auth.tokens import AuthenticatedUser, InvalidToken
from app.cache.client import build_redis, get_redis
from app.cache.rate_limit import (
    PAUSE_SECONDS,
    LimiterUnavailable,
    RateLimiter,
    client_ip,
    key_for,
)
from app.config import Settings
from app.database.dependencies import (
    get_platform_session,
    get_session,
    get_settings,
)
from app.main import app

pytestmark = pytest.mark.real_limiter

ADMIN_TOKEN = "a" * 40


def make_settings() -> Settings:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    settings.platform_admin_token = SecretStr(ADMIN_TOKEN)
    settings.app_platform_password = SecretStr("x")
    return settings


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Verifier:
    def verify(self, token: str) -> AuthenticatedUser:
        if token != "good":
            raise InvalidToken("bad")
        return AuthenticatedUser("https://limit.invalid", "someone")


class NobodySession:
    """Database jisme is user ka koi haq nahi."""

    def execute(self, *_args: object) -> Any:
        return SimpleNamespace(
            scalar_one_or_none=lambda: None, one_or_none=lambda: None
        )


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Redis band hai: us port par koi nahi sun raha."""
    dead = build_redis("127.0.0.1", free_port())
    app.dependency_overrides[get_redis] = lambda: dead
    app.dependency_overrides[get_settings] = make_settings
    app.dependency_overrides[get_token_verifier] = Verifier
    app.dependency_overrides[get_session] = NobodySession
    app.dependency_overrides[get_platform_session] = NobodySession
    yield TestClient(app)
    app.dependency_overrides.clear()


# --- Redis band ---


@pytest.mark.parametrize("token", [ADMIN_TOKEN, "wrong", None])
def test_admin_is_closed_without_redis(client: TestClient, token: str | None) -> None:
    headers = {"X-Admin-Token": token} if token else {}
    response = client.get("/tenants/none", headers=headers)
    assert response.status_code == 503
    assert response.json()["detail"] == "Admin access is not available"


def test_normal_users_continue_without_redis(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored: list[str] = []
    monkeypatch.setattr(
        authorization,
        "record_denied_access",
        lambda _session, **event: stored.append(event["permission"]),
    )
    good = {"Authorization": "Bearer good"}
    for _ in range(130):  # hadd (120) se zyada
        assert client.get("/auth/me", headers=good).status_code == 200
    for _ in range(35):  # hadd (30) se zyada
        assert client.get("/auth/me").status_code == 401
    url = f"/tenants/{uuid4()}/settings"
    assert client.get(url, headers=good).status_code == 403
    assert stored == ["tenant_settings.read"]


def test_redis_failure_log_has_no_connection_details(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        client.get("/tenants/none", headers={"X-Admin-Token": ADMIN_TOKEN})
        client.get("/health/redis")
    assert "rate limiting unavailable: ConnectionError" in caplog.text
    assert "redis health check failed: ConnectionError" in caplog.text
    assert "127.0.0.1" not in caplog.text
    assert ADMIN_TOKEN not in caplog.text


def test_health_redis_is_503_without_details(client: TestClient) -> None:
    response = client.get("/health/redis")
    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy", "redis": "down"}
    # Redis band hone se baaki health check nahi badalta.
    assert client.get("/health").status_code == 200


def test_silent_redis_does_not_hold_requests() -> None:
    """Redis connection le leta hai par jawab nahi deta (atka hua)."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(16)
        limiter = RateLimiter(build_redis("127.0.0.1", server.getsockname()[1]))
        started = time.monotonic()
        for _ in range(50):
            with pytest.raises(LimiterUnavailable):
                limiter.hit("t", "x", 1)
        # Pehli request thoda rukti hai, baaki turant: Redis se poochte hi nahi.
        assert time.monotonic() - started < 1.5


def test_limiter_asks_redis_again_after_the_pause() -> None:
    now = SimpleNamespace(value=100.0)

    class Script:
        failing = True

        def __call__(self, **_kwargs: object) -> list[int]:
            if self.failing:
                raise ConnectionError
            return [1, 60_000]

    script = Script()
    redis: Any = SimpleNamespace(register_script=lambda _source: script)
    limiter = RateLimiter(redis, clock=lambda: now.value)
    with pytest.raises(LimiterUnavailable):
        limiter.hit("t", "x", 1)
    script.failing = False
    with pytest.raises(LimiterUnavailable):
        limiter.hit("t", "x", 1)
    now.value += PAUSE_SECONDS
    assert limiter.hit("t", "x", 1) is None


# --- settings ---


def test_default_limits_are_the_approved_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    names = ("ADMIN_FAILURES", "LOGIN_FAILURES", "USER_REQUESTS", "USER_DENIALS")
    for name in names:
        monkeypatch.delenv(f"RATE_LIMIT_{name}", raising=False)
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert [getattr(settings, f"rate_limit_{n.lower()}") for n in names] == [
        5,
        30,
        120,
        20,
    ]
    monkeypatch.setenv("RATE_LIMIT_USER_REQUESTS", "7")
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.rate_limit_user_requests == 7


@pytest.mark.parametrize("value", ["0", "-1", "many"])
def test_a_limit_cannot_be_switched_off_by_mistake(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("RATE_LIMIT_ADMIN_FAILURES", value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


# --- IP address ---


def request_from(host: str | None) -> Request:
    client = None if host is None else (host, 1234)
    return Request({"type": "http", "client": client, "headers": []})


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("::ffff:203.0.113.9", "203.0.113.9"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"),
        ("fe80::1%eth0", "fe80::/64"),
        ("not-an-ip", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_client_ip(host: str | None, expected: str) -> None:
    assert client_ip(request_from(host)) == expected


def ip_seen_through(trusted: str, peer: str, forwarded: str) -> str:
    """Uvicorn jaisa hi raasta: peer se request, X-Forwarded-For ke saath."""
    small = FastAPI()

    @small.get("/ip")
    def ip(request: Request) -> str:
        return client_ip(request)

    wrapped: Any = ProxyHeadersMiddleware(small, trusted_hosts=trusted)  # pyright: ignore[reportArgumentType]
    client = TestClient(wrapped, client=(peer, 1234))
    return client.get("/ip", headers={"X-Forwarded-For": forwarded}).json()


@pytest.mark.parametrize(
    ("trusted", "peer", "forwarded", "expected"),
    [
        # Default: kisi par bharosa nahi, localhost par bhi nahi.
        ("", "198.51.100.1", "1.2.3.4", "198.51.100.1"),
        ("", "127.0.0.1", "1.2.3.4", "127.0.0.1"),
        # Load balancer se aayi request.
        ("10.0.0.0/24", "10.0.0.7", "1.2.3.4", "1.2.3.4"),
        # Client ne apni taraf se jhootha pata aage joda: aakhri asli wala chalta hai.
        ("10.0.0.0/24", "10.0.0.7", "9.9.9.9, 1.2.3.4", "1.2.3.4"),
        ("10.0.0.0/24", "10.0.0.7", "1.2.3.4, 10.0.0.8", "1.2.3.4"),
        # Load balancer ko chhod kar seedha aane wala.
        ("10.0.0.0/24", "198.51.100.1", "1.2.3.4", "198.51.100.1"),
        ("10.0.0.0/24", "10.0.0.7", "garbage", "unknown"),
    ],
)
def test_forwarded_header_counts_only_from_a_trusted_proxy(
    trusted: str, peer: str, forwarded: str, expected: str
) -> None:
    assert ip_seen_through(trusted, peer, forwarded) == expected


def test_key_hides_the_identity() -> None:
    key = key_for("user-requests", "https://issuer\0user-123")
    assert "user-123" not in key and "issuer" not in key
    assert key != key_for("user-denials", "https://issuer\0user-123")
    assert key == key_for("user-requests", "https://issuer\0user-123")


def test_redis_client_does_not_retry_on_its_own() -> None:
    client: Redis = build_redis("127.0.0.1", 1)
    options = client.connection_pool.connection_kwargs
    assert options["socket_timeout"] == options["socket_connect_timeout"] == 0.25
    assert options["retry"].get_retries() == 0
