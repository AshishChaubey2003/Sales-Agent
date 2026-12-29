import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.database.dependencies import get_session, get_settings
from app.main import app

TENANT_ID = UUID("44444444-4444-4444-4444-444444444444")
TOKEN = "t" * 40
HEADERS = {"X-Admin-Token": TOKEN}
BODY = {"slug": "acme", "name": "Acme"}
TENANT_ROW = SimpleNamespace(id=TENANT_ID, slug="acme", name="Acme", status="active")


class RecordingSession:
    """Nakli session: yaad rakhta hai ki kya chala aur commit hua ya nahi."""

    def __init__(self, fail_on_audit: bool = False) -> None:
        self.statements: list[str] = []
        self.params: list[dict[str, Any]] = []
        self.committed = False
        self.fail_on_audit = fail_on_audit

    def execute(self, statement: Any, params: Any = None) -> Any:
        sql = str(statement)
        if self.fail_on_audit and "INSERT INTO audit_events" in sql:
            raise OperationalError("INSERT", {}, Exception("audit failed"))
        self.statements.append(sql)
        self.params.append(params or {})
        return SimpleNamespace(one=lambda: TENANT_ROW, one_or_none=lambda: TENANT_ROW)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        return None

    def index_of(self, fragment: str) -> int:
        found = [i for i, sql in enumerate(self.statements) if fragment in sql]
        assert len(found) == 1, f"expected exactly one statement with {fragment!r}"
        return found[0]


def make_settings() -> Settings:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        app_runtime_password=SecretStr("x"),
    )
    settings.platform_admin_token = SecretStr(TOKEN)
    return settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    # raise_server_exceptions=False: 500 ko test me response ki tarah dekhne ke liye.
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def use(session: RecordingSession) -> None:
    app.dependency_overrides[get_settings] = make_settings
    app.dependency_overrides[get_session] = lambda: session


def test_create_tenant_writes_one_audit_event(client: TestClient) -> None:
    session = RecordingSession()
    use(session)
    response = client.post("/tenants", json=BODY, headers=HEADERS)
    assert response.status_code == 201
    admin_flag = session.index_of("app.platform_admin")
    insert_tenant = session.index_of("INSERT INTO tenants")
    set_context = session.index_of("app.tenant_id")
    audit = session.index_of("INSERT INTO audit_events")
    assert admin_flag < insert_tenant < set_context < audit
    params = session.params[audit]
    assert params["action"] == "tenant.create"
    assert params["actor_type"] == "platform_admin"
    assert params["outcome"] == "success"
    assert params["tenant_id"] == TENANT_ID
    assert params["resource_id"] == str(TENANT_ID)
    assert session.committed


def test_audit_row_carries_the_response_request_id(client: TestClient) -> None:
    session = RecordingSession()
    use(session)
    response = client.post("/tenants", json=BODY, headers=HEADERS)
    audit = session.index_of("INSERT INTO audit_events")
    request_id = session.params[audit]["request_id"]
    assert request_id
    assert request_id == response.headers["X-Request-ID"]


def test_audit_detail_has_only_the_slug_and_no_secrets(client: TestClient) -> None:
    session = RecordingSession()
    use(session)
    client.post("/tenants", json=BODY, headers=HEADERS)
    audit = session.index_of("INSERT INTO audit_events")
    assert json.loads(session.params[audit]["detail"]) == {"slug": "acme"}
    assert TOKEN not in str(session.params)


def test_tenant_is_not_committed_when_audit_fails(client: TestClient) -> None:
    session = RecordingSession(fail_on_audit=True)
    use(session)
    response = client.post("/tenants", json=BODY, headers=HEADERS)
    assert response.status_code == 500
    assert not session.committed


def test_get_tenant_sets_platform_admin_flag_before_the_query(
    client: TestClient,
) -> None:
    session = RecordingSession()
    use(session)
    response = client.get("/tenants/acme", headers=HEADERS)
    assert response.status_code == 200
    flag = session.index_of("app.platform_admin")
    select = session.index_of("FROM tenants WHERE slug")
    assert flag < select
