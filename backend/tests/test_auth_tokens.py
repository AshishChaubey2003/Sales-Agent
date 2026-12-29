"""Token jaanch ke tests. Keys yahin banti hain; Keycloak ki zaroorat nahi."""

import json
import time
from collections.abc import Iterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from pydantic import ValidationError

from app.auth.dependencies import get_token_verifier
from app.auth.tokens import (
    CACHE_SECONDS,
    MIN_REFRESH_SECONDS,
    InvalidToken,
    JwksCache,
    KeysUnavailable,
    TokenVerifier,
    fetch_jwks,
)
from app.config import Settings
from app.main import app

ISSUER = "http://localhost:8080/realms/sales-agent"
AUDIENCE = "sales-agent-api"


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY_1 = new_key()
KEY_2 = new_key()


def jwk(key: rsa.RSAPrivateKey, kid: str) -> dict[str, Any]:
    data = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    return data | {"kid": kid, "use": "sig", "alg": "RS256"}


class FakeKeycloak:
    """JWKS endpoint ki jagah. `down` se band kar sakte hain."""

    def __init__(self) -> None:
        self.keys = [jwk(KEY_1, "k1")]
        self.down = False
        self.calls = 0

    def __call__(self, url: str) -> dict[str, Any]:
        self.calls += 1
        if self.down:
            raise OSError("connection refused")
        return {"keys": self.keys}


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_token(
    key: rsa.RSAPrivateKey = KEY_1,
    kid: str | None = "k1",
    drop: str | None = None,
    **changes: Any,
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": [AUDIENCE, "account"],
        "sub": "user-1",
        "typ": "Bearer",
        "iat": now,
        "exp": now + 300,
    } | changes
    if drop:
        del claims[drop]
    headers = {"kid": kid} if kid else {}
    return jwt.encode(claims, key, algorithm="RS256", headers=headers)


@pytest.fixture
def keycloak() -> FakeKeycloak:
    return FakeKeycloak()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(keycloak: FakeKeycloak, clock: Clock) -> Iterator[TestClient]:
    cache = JwksCache("http://keys.invalid", fetch=keycloak, clock=clock)
    verifier = TokenVerifier(ISSUER, AUDIENCE, cache)
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    yield TestClient(app)
    app.dependency_overrides.clear()


def me(client: TestClient, token: str) -> Any:
    return client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})


def test_valid_token_is_accepted(client: TestClient) -> None:
    response = me(client, make_token())
    assert response.status_code == 200
    assert response.json() == {"issuer": ISSUER, "subject": "user-1"}


@pytest.mark.parametrize(
    "token",
    [
        make_token(exp=int(time.time()) - 60),
        make_token(nbf=int(time.time()) + 600),
        make_token(iss="http://evil.example/realms/sales-agent"),
        make_token(aud="some-other-api"),
        make_token(key=KEY_2),  # sahi kid, galat signature
        make_token(typ="ID"),
        make_token(sub=""),
        make_token(drop="exp"),
        make_token(drop="iss"),
        make_token(drop="aud"),
        make_token(drop="sub"),
        make_token(kid=None),
        make_token(kid="unknown"),
        jwt.encode({"sub": "x"}, "s" * 32, algorithm="HS256", headers={"kid": "k1"}),
        jwt.encode({"sub": "x"}, "", algorithm="none", headers={"kid": "k1"}),
        "not-a-jwt",
    ],
    ids=[
        "expired",
        "not-yet-valid",
        "wrong-issuer",
        "wrong-audience",
        "bad-signature",
        "id-token",
        "empty-sub",
        "no-exp",
        "no-iss",
        "no-aud",
        "no-sub",
        "no-kid",
        "unknown-kid",
        "hs256",
        "alg-none",
        "garbage",
    ],
)
def test_bad_tokens_get_401(client: TestClient, token: str) -> None:
    response = me(client, token)
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid token"
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("header", [None, "Basic abc", "Bearer"])
def test_missing_token_gets_401(client: TestClient, header: str | None) -> None:
    headers = {"Authorization": header} if header else {}
    response = client.get("/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_keys_unavailable_gets_503(client: TestClient, keycloak: FakeKeycloak) -> None:
    keycloak.down = True
    assert me(client, make_token()).status_code == 503


def test_not_configured_gets_503() -> None:
    app.dependency_overrides[get_token_verifier] = lambda: None
    try:
        assert me(TestClient(app), make_token()).status_code == 503
    finally:
        app.dependency_overrides.clear()


def test_key_rotation_loads_new_key(
    client: TestClient, keycloak: FakeKeycloak, clock: Clock
) -> None:
    assert me(client, make_token()).status_code == 200
    keycloak.keys = [jwk(KEY_2, "k2")]
    rotated = make_token(key=KEY_2, kid="k2")
    clock.now += MIN_REFRESH_SECONDS
    assert me(client, rotated).status_code == 200
    # Hataayi gayi key ab nahi chalti.
    assert me(client, make_token()).status_code == 401


def test_unknown_kid_does_not_flood_keycloak(
    client: TestClient, keycloak: FakeKeycloak
) -> None:
    for number in range(20):
        assert me(client, make_token(kid=f"x{number}")).status_code == 401
    assert keycloak.calls == 1


def test_cached_keys_survive_an_outage(keycloak: FakeKeycloak, clock: Clock) -> None:
    cache = JwksCache("http://keys.invalid", fetch=keycloak, clock=clock)
    cache.get("k1")
    keycloak.down = True
    clock.now += CACHE_SECONDS
    assert cache.get("k1") is not None
    assert keycloak.calls == 2
    with pytest.raises(KeysUnavailable):
        cache.get("k2")


def test_broken_jwks_document_is_unavailable(clock: Clock) -> None:
    cache = JwksCache("http://keys.invalid", fetch=lambda url: {}, clock=clock)
    with pytest.raises(KeysUnavailable):
        cache.get("k1")


def test_encryption_keys_are_ignored(keycloak: FakeKeycloak, clock: Clock) -> None:
    keycloak.keys = [jwk(KEY_1, "k1") | {"use": "enc"}]
    cache = JwksCache("http://keys.invalid", fetch=keycloak, clock=clock)
    with pytest.raises(InvalidToken):
        cache.get("k1")


def test_fetch_jwks_reads_json(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    monkeypatch.setattr(
        "app.auth.tokens.urlopen", lambda url, timeout: io.BytesIO(b'{"keys": []}')
    )
    assert fetch_jwks("http://keys.invalid") == {"keys": []}


def test_verifier_is_built_from_settings_once() -> None:
    settings = Settings(keycloak_issuer=ISSUER, keycloak_jwks_url="http://k.invalid")
    first = get_token_verifier(settings)
    assert first is not None and first is get_token_verifier(settings)
    assert get_token_verifier(Settings(keycloak_issuer="")) is None


def test_jwks_url_must_be_http() -> None:
    with pytest.raises(ValidationError):
        Settings(keycloak_jwks_url="file:///etc/passwd")
