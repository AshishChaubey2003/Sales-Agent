"""P2-11: asli Redis ke saath. Har test apna naya IP ya user use karta hai."""

import os
import random
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from multiprocessing import get_context
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from redis import Redis

from app.auth import authorization
from app.auth.dependencies import get_token_verifier
from app.auth.tokens import AuthenticatedUser, InvalidToken
from app.cache.client import build_redis, get_redis
from app.cache.rate_limit import RateLimiter, key_for
from app.config import Settings
from app.database.dependencies import (
    get_platform_session,
    get_session,
    get_settings,
)
from app.main import app

pytestmark = [
    pytest.mark.real_limiter,
    pytest.mark.skipif(
        os.environ.get("INTEGRATION_REDIS") != "1",
        reason="needs a real Redis (set INTEGRATION_REDIS=1)",
    ),
]

ADMIN_TOKEN = "a" * 40
ADMIN = {"X-Admin-Token": ADMIN_TOKEN}
WRONG = {"X-Admin-Token": "wrong"}


def new_redis() -> Redis:
    """Alag client = alag API worker jaisa."""
    build_redis.cache_clear()
    host = os.environ.get("REDIS_HOST", "localhost")
    return build_redis(host, int(os.environ.get("REDIS_PORT", "6379")))


def new_ip() -> str:
    return ".".join(["10", *(str(random.randint(1, 254)) for _ in range(3))])


def make_settings() -> Settings:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    settings.platform_admin_token = SecretStr(ADMIN_TOKEN)
    settings.app_platform_password = SecretStr("x")
    return settings


class Verifier:
    """Token "user-<kuch>" sahi hai aur wahi user ID hai."""

    def verify(self, token: str) -> AuthenticatedUser:
        if not token.startswith("user-"):
            raise InvalidToken("bad")
        return AuthenticatedUser("https://limit.invalid", token)


class NobodySession:
    def execute(self, *_args: object) -> Any:
        return SimpleNamespace(
            scalar_one_or_none=lambda: None, one_or_none=lambda: None
        )


@pytest.fixture
def redis() -> Redis:
    return new_redis()


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """security_events me jaane wale records."""
    records: list[str] = []
    monkeypatch.setattr(
        authorization,
        "record_denied_access",
        lambda _session, **event: records.append(event["subject"]),
    )
    return records


Connect = Callable[[str], TestClient]


@pytest.fixture
def connect(redis: Redis, stored: list[str]) -> Iterator[Connect]:
    app.dependency_overrides[get_redis] = lambda: redis
    app.dependency_overrides[get_settings] = make_settings
    app.dependency_overrides[get_token_verifier] = Verifier
    app.dependency_overrides[get_session] = NobodySession
    app.dependency_overrides[get_platform_session] = NobodySession
    yield lambda ip: TestClient(app, client=(ip, 1234))
    app.dependency_overrides.clear()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_429(response: Any) -> None:
    assert response.status_code == 429
    assert response.json()["detail"] == "Too many requests"
    assert 1 <= int(response.headers["Retry-After"]) <= 60


# --- chaaron hadd ---


def test_admin_failures(connect: Connect) -> None:
    client = connect(new_ip())
    url = "/tenants/none"
    statuses = [client.get(url, headers=WRONG).status_code for _ in range(4)]
    statuses.append(client.get(url).status_code)  # bina token bhi gina jata hai
    assert statuses == [401] * 5
    assert_429(client.get(url, headers=WRONG))
    # Sahi token bhi ruka, warna hadd ke baad bhi token aazma sakte.
    assert_429(client.get(url, headers=ADMIN))
    # Dusra IP alag gina jata hai.
    assert connect(new_ip()).get(url, headers=ADMIN).status_code == 404


def test_correct_admin_token_is_never_counted(connect: Connect) -> None:
    client = connect(new_ip())
    for _ in range(20):
        assert client.get("/tenants/none", headers=ADMIN).status_code == 404
    assert client.get("/tenants/none", headers=WRONG).status_code == 401


def test_login_failures(connect: Connect) -> None:
    client = connect(new_ip())
    for number in range(30):
        headers = bearer("bad") if number % 2 else {}
        response = client.get("/auth/me", headers=headers)
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
    assert_429(client.get("/auth/me"))
    assert_429(client.get("/auth/me", headers=bearer("bad")))
    # Usi IP ke peeche baithe sahi user par asar nahi.
    good = bearer(f"user-{uuid4()}")
    assert client.get("/auth/me", headers=good).status_code == 200


def test_user_requests(connect: Connect) -> None:
    user = bearer(f"user-{uuid4()}")
    # Ginti user par hai: IP badalne se hadd nahi badalti.
    for _ in range(120):
        response = connect(new_ip()).get("/auth/me", headers=user)
        assert response.status_code == 200
    assert_429(connect(new_ip()).get("/auth/me", headers=user))
    other = bearer(f"user-{uuid4()}")
    assert connect(new_ip()).get("/auth/me", headers=other).status_code == 200


def test_user_denials_also_cap_the_stored_events(
    connect: Connect, stored: list[str]
) -> None:
    client = connect(new_ip())
    user = bearer(f"user-{uuid4()}")
    for _ in range(20):
        url = f"/tenants/{uuid4()}/settings"
        assert client.get(url, headers=user).status_code == 403
    for _ in range(5):
        assert_429(client.get(f"/tenants/{uuid4()}/settings", headers=user))
    assert len(stored) == 20
    # Jo is user ko allowed hai wo ab bhi chalta hai.
    assert client.get("/auth/me", headers=user).status_code == 200


def test_limits_come_from_the_settings(connect: Connect) -> None:
    settings = make_settings()
    settings.rate_limit_user_requests = 2
    app.dependency_overrides[get_settings] = lambda: settings
    client, user = connect(new_ip()), bearer(f"user-{uuid4()}")
    codes = [client.get("/auth/me", headers=user).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# --- ginti ---


def test_counter_resets_exactly_when_retry_after_says(redis: Redis) -> None:
    limiter = RateLimiter(redis, window_ms=1500)
    who = str(uuid4())
    assert limiter.hit("t", who, 1) is None
    retry_after = limiter.hit("t", who, 1)
    assert retry_after in (1, 2)
    assert retry_after is not None
    time.sleep(retry_after)
    assert limiter.hit("t", who, 1) is None


def test_blocked_requests_do_not_extend_the_wait(redis: Redis) -> None:
    limiter = RateLimiter(redis, window_ms=1000)
    who = str(uuid4())
    started = time.monotonic()
    limiter.hit("t", who, 1)
    while limiter.hit("t", who, 1) is not None:
        assert time.monotonic() - started < 2
        time.sleep(0.02)
    assert time.monotonic() - started >= 0.95


def test_retry_after_matches_the_remaining_time(redis: Redis) -> None:
    limiter = RateLimiter(redis)
    who = str(uuid4())
    limiter.hit("t", who, 1)
    redis.pexpire(key_for("t", who), 7_500)
    assert limiter.hit("t", who, 1) == 8
    assert limiter.blocked("t", who, 1) == 8


def test_looking_does_not_count(redis: Redis) -> None:
    limiter = RateLimiter(redis)
    who = str(uuid4())
    for _ in range(5):
        assert limiter.blocked("t", who, 1) is None
    assert redis.exists(key_for("t", who)) == 0


def test_counter_without_expiry_is_repaired(redis: Redis) -> None:
    who = str(uuid4())
    redis.set(key_for("t", who), 99)
    assert RateLimiter(redis).hit("t", who, 5) == 60
    assert 0 < cast(int, redis.pttl(key_for("t", who))) <= 60_000


def test_script_survives_a_redis_restart(redis: Redis) -> None:
    limiter = RateLimiter(redis)
    limiter.hit("t", str(uuid4()), 1)
    redis.script_flush()  # restart ke baad Redis script bhool jata hai
    assert limiter.hit("t", str(uuid4()), 1) is None


def test_concurrent_requests_are_counted_exactly(redis: Redis) -> None:
    limiter = RateLimiter(redis)
    who = str(uuid4())
    with ThreadPoolExecutor(20) as pool:
        results = list(pool.map(lambda _: limiter.hit("t", who, 50), range(200)))
    assert results.count(None) == 50
    assert redis.get(key_for("t", who)) == b"200"


def worker_hits(who: str) -> int:
    """Alag process, apna Redis connection: kitni requests pass hui."""
    limiter = RateLimiter(new_redis())
    return sum(limiter.hit("t", who, 50) is None for _ in range(50))


def test_separate_worker_processes_share_one_limit() -> None:
    who = str(uuid4())
    with ProcessPoolExecutor(4, mp_context=get_context("spawn")) as pool:
        allowed = list(pool.map(worker_hits, [who] * 4))
    assert sum(allowed) == 50


def test_concurrent_admin_guesses_get_five_answers(connect: Connect) -> None:
    client = connect(new_ip())
    with ThreadPoolExecutor(10) as pool:
        codes = list(
            pool.map(
                lambda _: client.get("/tenants/none", headers=WRONG).status_code,
                range(40),
            )
        )
    assert sorted(codes) == [401] * 5 + [429] * 35


# --- Redis me kya jata hai ---


def test_redis_holds_no_token_user_id_or_ip(connect: Connect, redis: Redis) -> None:
    before = set(cast(Iterator[bytes], redis.scan_iter("*")))
    ip, subject = new_ip(), f"user-{uuid4()}"
    client = connect(ip)
    client.get("/tenants/none", headers={"X-Admin-Token": "secret-guess"})
    client.get("/auth/me", headers=bearer("secret-bearer"))
    client.get(f"/tenants/{uuid4()}/settings", headers=bearer(subject))
    added = set(cast(Iterator[bytes], redis.scan_iter("*"))) - before
    assert len(added) == 4
    dump = " ".join(
        f"{key.decode()}={cast(bytes, redis.get(key)).decode()}" for key in added
    )
    for raw in ("secret-guess", "secret-bearer", subject, subject[5:], ip, "limit.inv"):
        assert raw not in dump
    assert all(cast(bytes, redis.get(key)) == b"1" for key in added)
    assert all(0 < cast(int, redis.pttl(key)) <= 60_000 for key in added)


def test_health_redis_is_healthy(connect: Connect) -> None:
    response = connect(new_ip()).get("/health/redis")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "redis": "up"}
