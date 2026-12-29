import json
import logging
import re
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.middleware import REQUEST_ID_HEADER, install_request_handling
from app.config import Settings
from app.database.dependencies import get_session, get_settings
from app.main import app

TOKEN = "t" * 40
HEX32 = re.compile(r"[0-9a-f]{32}")


def make_settings() -> Settings:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        app_runtime_password=SecretStr("x"),
    )
    settings.platform_admin_token = SecretStr(TOKEN)
    return settings


class FakeSession:
    def execute(self, statement: Any, params: Any = None) -> Any:
        row = SimpleNamespace(id="x", slug="s", name="n", status="active")
        return SimpleNamespace(one=lambda: row, one_or_none=lambda: None)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None


@pytest.fixture
def client() -> Iterator[TestClient]:
    app.dependency_overrides[get_settings] = make_settings
    app.dependency_overrides[get_session] = lambda: FakeSession()
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_response_has_generated_request_id(client: TestClient) -> None:
    response = client.get("/health")
    assert HEX32.fullmatch(response.headers[REQUEST_ID_HEADER])


def test_each_request_gets_a_different_id(client: TestClient) -> None:
    first = client.get("/health").headers[REQUEST_ID_HEADER]
    second = client.get("/health").headers[REQUEST_ID_HEADER]
    assert first != second


def test_valid_incoming_id_is_kept(client: TestClient) -> None:
    response = client.get("/health", headers={REQUEST_ID_HEADER: "trace-12345.abc_X"})
    assert response.headers[REQUEST_ID_HEADER] == "trace-12345.abc_X"


@pytest.mark.parametrize("bad", ["short", "has space in it", "x" * 65, "a;b=c,d.1234"])
def test_invalid_incoming_id_is_replaced(client: TestClient, bad: str) -> None:
    response = client.get("/health", headers={REQUEST_ID_HEADER: bad})
    assert HEX32.fullmatch(response.headers[REQUEST_ID_HEADER])


def test_error_body_carries_the_same_request_id(client: TestClient) -> None:
    response = client.get("/tenants/acme")
    assert response.status_code == 401
    assert response.json()["request_id"] == response.headers[REQUEST_ID_HEADER]
    assert response.json()["detail"] == "Invalid admin token"


def test_validation_error_carries_request_id(client: TestClient) -> None:
    response = client.post(
        "/tenants", json={"slug": "Bad Slug"}, headers={"X-Admin-Token": TOKEN}
    )
    assert response.status_code == 422
    assert response.json()["request_id"] == response.headers[REQUEST_ID_HEADER]


def test_non_ascii_admin_token_gives_401_not_500(client: TestClient) -> None:
    response = client.get(
        "/tenants/acme", headers={"X-Admin-Token": "é€".encode("latin-1", "ignore")}
    )
    assert response.status_code == 401


def test_unhandled_error_is_generic_500_with_request_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = FastAPI()
    install_request_handling(broken)

    @broken.get("/boom")
    def boom() -> None:
        raise RuntimeError("db password=hunter2 exploded")

    with caplog.at_level(logging.ERROR):
        response = TestClient(broken, raise_server_exceptions=False).get("/boom")
    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "Internal server error"
    assert body["request_id"] == response.headers[REQUEST_ID_HEADER]
    assert "hunter2" not in response.text and "RuntimeError" not in response.text
    assert any(r.exc_info for r in caplog.records)  # traceback sirf log me


def test_access_log_has_request_id_and_no_query_string(
    caplog: pytest.LogCaptureFixture, client: TestClient
) -> None:
    with caplog.at_level(logging.INFO, logger="app.access"):
        response = client.get("/health?token=abc123secret")
    record = next(r for r in caplog.records if r.name == "app.access")
    assert record.path == "/health"  # pyright: ignore[reportAttributeAccessIssue]
    assert record.status == 200  # pyright: ignore[reportAttributeAccessIssue]
    assert "abc123secret" not in json.dumps(record.__dict__, default=str)
    assert response.headers[REQUEST_ID_HEADER]
