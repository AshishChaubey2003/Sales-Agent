"""P2-8: 403 ka pakka record, asli Postgres aur asli app_runtime role se."""

import logging
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, Row, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_token_verifier, require_user
from app.auth.tokens import AuthenticatedUser, InvalidToken
from app.config import MigrationSettings, Settings
from app.database import security_events
from app.database.dependencies import get_session
from app.database.session import build_database_url, build_runtime_database_url
from app.database.tenant_context import set_tenant
from app.main import app

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

ISSUER = "https://sec.invalid"
CLEANUP = (
    "DELETE FROM tenants WHERE slug IN ('se-a', 'se-b')",
    "DELETE FROM users WHERE issuer = 'https://sec.invalid'",
)


@pytest.fixture(scope="module")
def owner_engine() -> Iterator[Engine]:
    settings = MigrationSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime_engine() -> Iterator[Engine]:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    url = build_runtime_database_url(settings)
    engine = create_engine(url, pool_size=1, max_overflow=0)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def ids(owner_engine: Engine) -> Iterator[dict[str, UUID]]:
    """Tenant A me ek admin (settings padh sakta hai). Tenant B me koi nahi."""
    with owner_engine.begin() as conn:
        for statement in CLEANUP:
            conn.execute(text(statement))
        ids = {
            slug: conn.execute(
                text("INSERT INTO tenants (slug, name) VALUES (:s, :s) RETURNING id"),
                {"s": f"se-{slug}"},
            ).scalar_one()
            for slug in ("a", "b")
        }
        ids["user"] = conn.execute(
            text("INSERT INTO users (issuer, subject) VALUES (:i, 'u') RETURNING id"),
            {"i": ISSUER},
        ).scalar_one()
        conn.execute(
            text("INSERT INTO tenant_settings (tenant_id) VALUES (:t)"), {"t": ids["a"]}
        )
        conn.execute(
            text(
                "INSERT INTO memberships (tenant_id, user_id, role_id, status) "
                "SELECT :t, :u, id, 'active' FROM roles "
                "WHERE tenant_id IS NULL AND name = 'admin'"
            ),
            {"t": ids["a"], "u": ids["user"]},
        )
    yield ids
    with owner_engine.begin() as conn:
        for statement in CLEANUP:
            conn.execute(text(statement))


@pytest.fixture
def client(runtime_engine: Engine, ids: dict[str, UUID]) -> Iterator[TestClient]:
    def session() -> Iterator[Session]:
        with Session(runtime_engine) as opened:
            yield opened

    app.dependency_overrides[get_session] = session
    app.dependency_overrides[require_user] = lambda: AuthenticatedUser(ISSUER, "u")
    yield TestClient(app)
    app.dependency_overrides.clear()


def events(engine: Engine) -> list[Row[Any]]:
    # Rows hat nahi sakti (append-only), isliye tests naye rows ginte hain.
    with engine.connect() as conn:
        return list(conn.execute(text("SELECT * FROM security_events ORDER BY id")))


def url(tenant: UUID) -> str:
    return f"/tenants/{tenant}/settings"


def test_denied_request_stores_every_field_once(
    client: TestClient, owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    before = len(events(owner_engine))
    response = client.get(url(ids["b"]))
    assert response.status_code == 403
    new = events(owner_engine)[before:]
    assert len(new) == 1
    row = new[0]._asdict()
    assert row.pop("id") > 0
    assert abs(datetime.now(UTC) - row.pop("created_at")) < timedelta(minutes=1)
    # Baaki poori row: koi aur column (jaise token) ho to ye fail hoga.
    assert row == {
        "user_id": ids["user"],
        "target_tenant_id": ids["b"],
        "permission": "tenant_settings.read",
        "request_id": response.headers["X-Request-ID"],
    }


def test_two_denied_requests_store_two_events_even_with_the_same_request_id(
    client: TestClient, owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    # request_id client bhej sakta hai: dohra kar record chhupana nahi chahiye.
    before = len(events(owner_engine))
    for _ in range(2):
        client.get(url(ids["b"]), headers={"X-Request-ID": "same-request-id"})
    assert len(events(owner_engine)) == before + 2


def test_user_without_a_database_row_is_stored_without_a_user_id(
    client: TestClient, owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    app.dependency_overrides[require_user] = lambda: AuthenticatedUser(ISSUER, "new")
    assert client.get(url(ids["a"])).status_code == 403
    last = events(owner_engine)[-1]
    assert (last.user_id, last.target_tenant_id) == (None, ids["a"])


def test_existing_and_unknown_tenants_look_the_same(
    client: TestClient, owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    unknown = uuid4()
    before = len(events(owner_engine))
    headers = {"X-Request-ID": "compare-tenants"}
    known = client.get(url(ids["b"]), headers=headers)
    missing = client.get(url(unknown), headers=headers)
    assert known.status_code == missing.status_code == 403
    assert known.json() == missing.json()
    assert events(owner_engine)[before + 1].target_tenant_id == unknown


def test_allowed_request_stores_nothing(
    client: TestClient, owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    before = len(events(owner_engine))
    assert client.get(url(ids["a"])).status_code == 200
    assert len(events(owner_engine)) == before


def test_401_stores_nothing(
    client: TestClient, owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    class RejectAll:
        def verify(self, token: str) -> AuthenticatedUser:
            raise InvalidToken("bad")

    del app.dependency_overrides[require_user]
    app.dependency_overrides[get_token_verifier] = RejectAll
    before = len(events(owner_engine))
    bad = {"Authorization": "Bearer bad"}
    assert client.get(url(ids["a"])).status_code == 401
    assert client.get(url(ids["a"]), headers=bad).status_code == 401
    assert len(events(owner_engine)) == before


def test_failed_insert_still_denies_and_leaks_nothing(
    client: TestClient,
    owner_engine: Engine,
    ids: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = security_events.INSERT_DENIAL.replace("security_events", "no_such_table")
    monkeypatch.setattr(security_events, "INSERT_DENIAL", broken)
    before = len(events(owner_engine))
    with caplog.at_level(logging.ERROR, logger="app.security"):
        response = client.get(url(ids["b"]))
    assert response.status_code == 403
    assert response.json()["detail"] == "Access denied"
    assert "no_such_table" not in response.text
    assert "security event not saved: ProgrammingError" in caplog.text
    assert "no_such_table" not in caplog.text
    assert len(events(owner_engine)) == before
    # Wahi connection agli request ke liye theek hai.
    assert client.get(url(ids["a"])).status_code == 200


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM security_events",
        "SELECT count(*) FROM security_events",
        "UPDATE security_events SET permission = 'x'",
        "DELETE FROM security_events",
        "TRUNCATE security_events",
        "INSERT INTO security_events (target_tenant_id, permission, created_at) "
        "VALUES (gen_random_uuid(), 'x', '2000-01-01')",
        "INSERT INTO security_events (target_tenant_id, permission) "
        "VALUES (gen_random_uuid(), 'x') RETURNING id",
    ],
)
def test_runtime_role_can_only_insert(
    runtime_engine: Engine, ids: dict[str, UUID], sql: str
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, ids["a"])
        with pytest.raises(DBAPIError, match="permission denied"):
            session.execute(text(sql))


def test_event_must_match_the_transaction_tenant(
    runtime_engine: Engine, ids: dict[str, UUID]
) -> None:
    insert = text(
        "INSERT INTO security_events (target_tenant_id, permission) VALUES (:t, 'x')"
    )
    with Session(runtime_engine) as session:
        set_tenant(session, ids["a"])
        with pytest.raises(DBAPIError, match="row-level security"):
            session.execute(insert, {"t": ids["b"]})


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE security_events SET permission = 'x'",
        "DELETE FROM security_events",
        "TRUNCATE security_events",
    ],
)
def test_owner_cannot_change_events_either(
    client: TestClient, owner_engine: Engine, ids: dict[str, UUID], sql: str
) -> None:
    client.get(url(ids["b"]))  # kam se kam ek row ho
    with owner_engine.connect() as conn, pytest.raises(DBAPIError, match="append-only"):
        conn.execute(text(sql))


def test_no_api_route_exposes_security_events() -> None:
    schema = TestClient(app).get("/openapi.json").text
    assert "security" + "_events" not in schema
    assert "security-events" not in schema
