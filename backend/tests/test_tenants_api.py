from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.database.dependencies import get_platform_session, get_settings
from app.main import app

TENANT_ID = UUID("33333333-3333-3333-3333-333333333333")


class DuplicateSlug(Exception):
    diag = SimpleNamespace(constraint_name="tenants_slug_key")


class FakeResult:
    def __init__(self, row: Any) -> None:
        self.row = row

    def one(self) -> Any:
        return self.row

    def one_or_none(self) -> Any:
        return self.row


class FakeSession:
    """Nakli session. duplicate=True ho to INSERT par IntegrityError deta hai."""

    def __init__(self, duplicate: bool = False, row: Any = None) -> None:
        self.duplicate = duplicate
        self.row = row or SimpleNamespace(
            id=TENANT_ID, slug="acme", name="Acme", status="active"
        )

    def execute(self, statement: Any, params: Any = None) -> FakeResult:
        if self.duplicate and "INSERT INTO tenants" in str(statement):
            raise IntegrityError("INSERT", {}, DuplicateSlug("duplicate"))
        return FakeResult(self.row)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None


def make_settings(token: str | None) -> Settings:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        app_runtime_password=SecretStr("x"),
        app_platform_password=SecretStr("y"),
    )
    settings.platform_admin_token = None if token is None else SecretStr(token)
    return settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield TestClient(app)
    app.dependency_overrides.clear()


def use(token: str | None, session: FakeSession) -> None:
    app.dependency_overrides[get_settings] = lambda: make_settings(token)
    app.dependency_overrides[get_platform_session] = lambda: session


BODY = {"slug": "acme", "name": "Acme"}
GOOD_TOKEN = "g" * 40
HEADERS = {"X-Admin-Token": GOOD_TOKEN}


def test_admin_endpoints_are_closed_when_no_token_is_configured(
    client: TestClient,
) -> None:
    use(None, FakeSession())
    assert client.post("/tenants", json=BODY, headers=HEADERS).status_code == 503


def test_empty_configured_token_keeps_endpoints_closed(client: TestClient) -> None:
    # Compose missing value ko "" bana deta hai. Khaali header se login na ho.
    use("", FakeSession())
    empty = {"X-Admin-Token": ""}
    assert client.post("/tenants", json=BODY, headers=empty).status_code == 503


def test_short_configured_token_keeps_endpoints_closed(client: TestClient) -> None:
    use("short", FakeSession())
    short = {"X-Admin-Token": "short"}
    assert client.post("/tenants", json=BODY, headers=short).status_code == 503


def test_wrong_or_missing_token_is_rejected(client: TestClient) -> None:
    use(GOOD_TOKEN, FakeSession())
    assert client.post("/tenants", json=BODY).status_code == 401
    bad = {"X-Admin-Token": "bad"}
    assert client.post("/tenants", json=BODY, headers=bad).status_code == 401


def test_create_tenant_returns_201(client: TestClient) -> None:
    use(GOOD_TOKEN, FakeSession())
    response = client.post("/tenants", json=BODY, headers=HEADERS)
    assert response.status_code == 201
    assert response.json()["slug"] == "acme"


def test_duplicate_slug_returns_409(client: TestClient) -> None:
    use(GOOD_TOKEN, FakeSession(duplicate=True))
    assert client.post("/tenants", json=BODY, headers=HEADERS).status_code == 409


def test_invalid_slug_is_rejected(client: TestClient) -> None:
    use(GOOD_TOKEN, FakeSession())
    bad = {"slug": "Bad Slug!", "name": "X"}
    assert client.post("/tenants", json=bad, headers=HEADERS).status_code == 422


def test_get_unknown_tenant_returns_404(client: TestClient) -> None:
    session = FakeSession()
    session.row = None
    use(GOOD_TOKEN, session)
    # FakeSession(row=None) ki jagah row ko seedha None karna padta hai.
    assert client.get("/tenants/nope", headers=HEADERS).status_code == 404


@pytest.mark.parametrize("password", [None, ""])
def test_missing_platform_password_closes_admin_endpoints(
    client: TestClient, password: str | None
) -> None:
    settings = make_settings(GOOD_TOKEN)
    settings.app_platform_password = None if password is None else SecretStr("")
    app.dependency_overrides[get_settings] = lambda: settings
    assert client.post("/tenants", json=BODY, headers=HEADERS).status_code == 503
    assert client.get("/tenants/acme", headers=HEADERS).status_code == 503
    assert client.get("/health").status_code == 200
