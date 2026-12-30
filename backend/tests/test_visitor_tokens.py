"""Visitor token + origin + CORS: bina database ke."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.public import PublicCorsMiddleware, normalize_origin, origin_allowed
from app.config import Settings
from app.visitor import tokens

SECRET = b"s" * 40
T, V = uuid4(), uuid4()


def test_roundtrip_carries_only_ids_and_expiry() -> None:
    token, exp = tokens.issue(SECRET, T, V, 60, now=1000)
    got = tokens.verify(SECRET, token, now=1010)
    assert (got.tenant_id, got.visitor_id, got.expires_at) == (
        T,
        V,
        exp == 1060 and 1060,
    )


def test_expired_token_is_refused() -> None:
    token, _ = tokens.issue(SECRET, T, V, 60, now=1000)
    with pytest.raises(tokens.InvalidVisitorToken):
        tokens.verify(SECRET, token, now=1061)


@pytest.mark.parametrize(
    "bad", ["", "x", "a.b", "a.b.c", "." * 5, "é" * 10, "A" * 2000]
)
def test_garbage_is_refused(bad: str) -> None:
    with pytest.raises(tokens.InvalidVisitorToken):
        tokens.verify(SECRET, bad)


def test_tampering_and_wrong_secret_are_refused() -> None:
    token, _ = tokens.issue(SECRET, T, V, 600)
    body, _, sig = token.partition(".")
    swapped, _ = tokens.issue(SECRET, uuid4(), V, 600)
    for forged in (f"{swapped.partition('.')[0]}.{sig}", f"{body}.{sig[:-2]}AA", body):
        with pytest.raises(tokens.InvalidVisitorToken):
            tokens.verify(SECRET, forged)
    with pytest.raises(tokens.InvalidVisitorToken):
        tokens.verify(b"t" * 40, token)


def test_origin_normalisation_and_allow_list() -> None:
    assert normalize_origin("HTTPS://Shop.Example.com/") == "https://shop.example.com"
    assert normalize_origin("http://localhost:5173") == "http://localhost:5173"
    for bad in (
        "shop.example.com",
        "https://a.com/path",
        "https://a.com?x=1",
        "ftp://a.com",
        "https://u:p@a.com",
        "javascript:alert(1)",
        "",
    ):
        assert normalize_origin(bad) is None
    allowed = ["https://shop.example.com"]
    assert origin_allowed("https://shop.example.com", allowed)
    assert not origin_allowed("https://shop.example.com.evil.io", allowed)
    assert not origin_allowed("http://shop.example.com", allowed)
    assert not origin_allowed(None, allowed)
    assert not origin_allowed("null", allowed)


def test_settings_reject_short_visitor_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, visitor_token_secret="short")  # pyright: ignore[reportCallIssue]
    blank = Settings(_env_file=None, visitor_token_secret="  ")  # pyright: ignore[reportCallIssue]
    assert blank.visitor_token_secret is None


def _app() -> TestClient:
    app = FastAPI()

    @app.get("/public/v1/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/other")
    def other() -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(PublicCorsMiddleware)
    return TestClient(app)


def test_cors_only_on_public_prefix() -> None:
    client = _app()
    pre = client.options(
        "/public/v1/ping",
        headers={"Origin": "https://x.io", "Access-Control-Request-Method": "POST"},
    )
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == "https://x.io"
    assert "Authorization" in pre.headers["access-control-allow-headers"]
    got = client.get("/public/v1/ping", headers={"Origin": "https://x.io"})
    assert got.headers["access-control-allow-origin"] == "https://x.io"
    assert (
        got.headers["vary"] == "Origin" and got.headers["cache-control"] == "no-store"
    )
    assert (
        "access-control-allow-origin"
        not in client.get("/other", headers={"Origin": "https://x.io"}).headers
    )
    assert "access-control-allow-origin" not in client.get("/public/v1/ping").headers
    assert "access-control-allow-credentials" not in got.headers
