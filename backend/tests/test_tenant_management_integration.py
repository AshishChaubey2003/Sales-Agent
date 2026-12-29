"""P2-10: tenant list, status aur settings, asli Postgres aur asli roles se."""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.api import tenants as tenants_module
from app.auth.dependencies import require_user
from app.auth.tokens import AuthenticatedUser
from app.config import BootstrapSettings, OwnerSettings, Settings
from app.database import dependencies
from app.database.migrate import migrate
from app.database.provision import provision
from app.database.session import (
    build_database_url,
    build_platform_database_url,
    build_runtime_database_url,
)
from app.database.tenant_context import set_tenant
from app.main import app
from tests.conftest import maintenance_role_parked

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

TOKEN = "m" * 40
HEADERS = {"X-Admin-Token": TOKEN}
ISSUER = "https://manage.invalid"
CACHES = (
    dependencies.get_settings,
    dependencies.get_engine,
    dependencies.get_session_factory,
    dependencies.get_platform_session_factory,
)
DEFAULTS = {
    "default_language": "en",
    "voice_recording_enabled": False,
    "retention_messages_days": 180,
    "retention_widget_sessions_days": 30,
    "retention_ai_traces_days": 30,
    "retention_voice_events_days": 30,
    "retention_audit_days": 365,
}


def bootstrap_settings() -> BootstrapSettings:
    return BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


def api_settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    engine = create_engine(build_database_url(bootstrap_settings()))
    yield engine
    engine.dispose()


def clean(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM tenants WHERE slug LIKE 'tm-%'"))
        conn.execute(text("DELETE FROM users WHERE issuer = :i"), {"i": ISSUER})


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, superuser: Engine) -> Iterator[TestClient]:
    monkeypatch.setenv("PLATFORM_ADMIN_TOKEN", TOKEN)
    for cache in CACHES:
        cache.cache_clear()
    clean(superuser)
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()
    clean(superuser)
    for cache in CACHES:
        cache.cache_clear()


def create(client: TestClient, slug: str) -> UUID:
    body = {"slug": slug, "name": slug}
    response = client.post("/tenants", json=body, headers=HEADERS)
    assert response.status_code == 201
    return UUID(response.json()["id"])


def log_in(engine: Engine, tenant: UUID, role: str) -> UUID:
    """`role` wala user banata hai; aage ki requests usi ki hongi."""
    with engine.begin() as conn:
        user = conn.execute(
            text("INSERT INTO users (issuer, subject) VALUES (:i, :s) RETURNING id"),
            {"i": ISSUER, "s": role},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO memberships (tenant_id, user_id, role_id, status) "
                "SELECT :t, :u, id, 'active' FROM roles "
                "WHERE tenant_id IS NULL AND name = :r"
            ),
            {"t": tenant, "u": user, "r": role},
        )
    app.dependency_overrides[require_user] = lambda: AuthenticatedUser(ISSUER, role)
    return user


def audit(engine: Engine, tenant: UUID) -> list[Any]:
    query = text(
        "SELECT action, actor_type, actor_user_id, request_id, detail "
        "FROM audit_events WHERE tenant_id = :t ORDER BY id"
    )
    with engine.connect() as conn:
        return list(conn.execute(query, {"t": tenant}))


def settings_count(engine: Engine, tenant: UUID) -> int:
    query = text("SELECT count(*) FROM tenant_settings WHERE tenant_id = :t")
    with engine.connect() as conn:
        return conn.execute(query, {"t": tenant}).scalar_one()


# --- company banana ---


def test_new_tenant_has_default_settings_at_once(
    client: TestClient, superuser: Engine
) -> None:
    tenant = create(client, "tm-a")
    log_in(superuser, tenant, "admin")
    response = client.get(f"/tenants/{tenant}/settings")
    assert (response.status_code, response.json()) == (200, DEFAULTS)


@pytest.mark.parametrize("broken", ["INSERT_SETTINGS", "audit"])
def test_tenant_settings_and_audit_are_all_or_nothing(
    client: TestClient,
    superuser: Engine,
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
) -> None:
    if broken == "audit":

        def fail(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("audit failed")

        monkeypatch.setattr(tenants_module, "record_audit_event", fail)
    else:
        monkeypatch.setattr(tenants_module, "INSERT_SETTINGS", "SELECT 1/0")
    body = {"slug": "tm-broken", "name": "x"}
    response = client.post("/tenants", json=body, headers=HEADERS)
    assert response.status_code == 500
    assert "division" not in response.text
    with superuser.connect() as conn:
        query = text("SELECT count(*) FROM tenants WHERE slug = 'tm-broken'")
        assert conn.execute(query).scalar_one() == 0


def test_only_a_duplicate_slug_is_reported_as_409(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    create(client, "tm-a")
    body = {"slug": "tm-a", "name": "x"}
    assert client.post("/tenants", json=body, headers=HEADERS).status_code == 409
    # Koi aur niyam toote to "slug already exists" jhooth hota.
    other = "INSERT INTO tenants (slug, name) VALUES (:slug, NULL) RETURNING id"
    monkeypatch.setattr(tenants_module, "INSERT_TENANT", other)
    body = {"slug": "tm-b", "name": "x"}
    assert client.post("/tenants", json=body, headers=HEADERS).status_code == 500


# --- list ---


def test_list_pages_through_every_tenant_once(client: TestClient) -> None:
    slugs = [f"tm-{letter}" for letter in "abcde"]
    for slug in reversed(slugs):
        create(client, slug)
    seen: list[str] = []
    after = "tm"
    while after is not None:
        response = client.get(
            "/tenants", params={"limit": 2, "after": after}, headers=HEADERS
        )
        assert response.status_code == 200
        page = response.json()
        assert len(page["items"]) <= 2
        seen += [item["slug"] for item in page["items"]]
        after = page["next_after"]
    assert [slug for slug in seen if slug.startswith("tm-")] == slugs


def test_list_filters_by_status(client: TestClient) -> None:
    create(client, "tm-a")
    create(client, "tm-b")
    client.patch("/tenants/tm-b", json={"status": "suspended"}, headers=HEADERS)
    response = client.get(
        "/tenants", params={"status": "suspended", "after": "tm"}, headers=HEADERS
    )
    slugs = [item["slug"] for item in response.json()["items"]]
    assert "tm-b" in slugs and "tm-a" not in slugs


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"status": "x"}])
def test_list_rejects_bad_parameters(
    client: TestClient, params: dict[str, object]
) -> None:
    assert client.get("/tenants", params=params, headers=HEADERS).status_code == 422


def test_admin_endpoints_need_the_token(client: TestClient) -> None:
    assert client.get("/tenants").status_code == 401
    body = {"status": "suspended"}
    assert client.patch("/tenants/tm-a", json=body).status_code == 401


# --- status ---


def test_suspend_stops_access_and_activate_restores_it(
    client: TestClient, superuser: Engine
) -> None:
    tenant = create(client, "tm-a")
    log_in(superuser, tenant, "owner")
    url = f"/tenants/{tenant}/settings"
    for status, expected in (("suspended", 403), ("active", 200)):
        response = client.patch(
            "/tenants/tm-a", json={"status": status}, headers=HEADERS
        )
        assert (response.status_code, response.json()["status"]) == (200, status)
        assert client.get(url).status_code == expected
        last = audit(superuser, tenant)[-1]
        assert (last.action, last.actor_type) == (
            "tenant.status_change",
            "platform_admin",
        )
        assert last.detail["to"] == status
        assert last.request_id == response.headers["X-Request-ID"]


def test_same_status_changes_nothing(client: TestClient, superuser: Engine) -> None:
    tenant = create(client, "tm-a")
    before = audit(superuser, tenant)
    body = {"status": "active"}
    assert client.patch("/tenants/tm-a", json=body, headers=HEADERS).status_code == 200
    assert audit(superuser, tenant) == before


def test_status_errors(client: TestClient, superuser: Engine) -> None:
    create(client, "tm-a")
    active = {"status": "active"}
    unknown = client.patch("/tenants/tm-none", json=active, headers=HEADERS)
    assert unknown.status_code == 404
    deleted = client.patch("/tenants/tm-a", json={"status": "deleted"}, headers=HEADERS)
    assert deleted.status_code == 422
    with superuser.begin() as conn:
        conn.execute(text("UPDATE tenants SET status = 'deleted' WHERE slug = 'tm-a'"))
    back = client.patch("/tenants/tm-a", json=active, headers=HEADERS)
    assert (back.status_code, back.json()["detail"]) == (409, "Tenant is deleted")


def test_platform_role_limits_in_the_database(
    client: TestClient, superuser: Engine
) -> None:
    first, second = create(client, "tm-a"), create(client, "tm-b")
    engine = create_engine(build_platform_database_url(api_settings()))
    cases = (
        (f"UPDATE tenants SET status = 'deleted' WHERE id = '{first}'", "row-level"),
        (f"UPDATE tenants SET name = 'x' WHERE id = '{first}'", "permission denied"),
        (
            f"INSERT INTO tenant_settings (tenant_id) VALUES ('{second}')",
            "row-level",
        ),
        (
            "INSERT INTO tenant_settings (tenant_id, retention_audit_days) "
            f"VALUES ('{first}', 1)",
            "permission denied",
        ),
        ("SELECT * FROM tenant_settings", "permission denied"),
    )
    try:
        for sql, message in cases:
            with Session(engine) as session:
                set_tenant(session, first)
                with pytest.raises(DBAPIError, match=message):
                    session.execute(text(sql))
    finally:
        engine.dispose()


# --- settings badalna ---


def test_admin_changes_settings_and_the_change_is_audited(
    client: TestClient, superuser: Engine
) -> None:
    tenant = create(client, "tm-a")
    user = log_in(superuser, tenant, "admin")
    url = f"/tenants/{tenant}/settings"
    # default_language wahi purani hai, isliye audit me nahi aani chahiye.
    body = {"default_language": "en", "retention_messages_days": 90}
    response = client.patch(url, json=body)
    expected = DEFAULTS | {"retention_messages_days": 90}
    assert (response.status_code, response.json()) == (200, expected)
    assert client.get(url).json() == expected
    last = audit(superuser, tenant)[-1]
    assert (last.action, last.actor_type, last.actor_user_id) == (
        "tenant_settings.update",
        "user",
        user,
    )
    assert last.detail == {"retention_messages_days": {"from": 180, "to": 90}}
    # Dobara wahi value: na badlav, na nayi audit row.
    count = len(audit(superuser, tenant))
    assert client.patch(url, json=body).status_code == 200
    assert len(audit(superuser, tenant)) == count


def test_agent_cannot_change_settings(client: TestClient, superuser: Engine) -> None:
    tenant = create(client, "tm-a")
    log_in(superuser, tenant, "agent")
    body = {"retention_messages_days": 90}
    assert client.patch(f"/tenants/{tenant}/settings", json=body).status_code == 403


def test_owner_cannot_change_another_tenants_settings(
    client: TestClient, superuser: Engine
) -> None:
    first, second = create(client, "tm-a"), create(client, "tm-b")
    log_in(superuser, first, "owner")
    body = {"retention_messages_days": 90}
    assert client.patch(f"/tenants/{second}/settings", json=body).status_code == 403
    with superuser.connect() as conn:
        query = text(
            "SELECT retention_messages_days FROM tenant_settings WHERE tenant_id = :t"
        )
        assert conn.execute(query, {"t": second}).scalar_one() == 180


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"default_language": None},
        {"retention_messages_days": 0},
        {"retention_messages_days": -5},
        {"retention_messages_days": 3651},
        {"default_language": "english please"},
        {"retention_audit_days": 1},
        {"voice_recording_enabled": True},
        {"tenant_id": "00000000-0000-0000-0000-000000000000"},
        # Default message retention 180 hai; voice usse zyada nahi ho sakti.
        {"retention_voice_events_days": 181},
    ],
)
def test_bad_or_closed_settings_are_rejected(
    client: TestClient, superuser: Engine, body: dict[str, object]
) -> None:
    tenant = create(client, "tm-a")
    log_in(superuser, tenant, "owner")
    before = audit(superuser, tenant)
    url = f"/tenants/{tenant}/settings"
    response = client.patch(url, json=body)
    assert response.status_code == 422
    assert "violates" not in response.text
    assert client.get(url).json() == DEFAULTS
    assert audit(superuser, tenant) == before


def test_missing_settings_row_is_404(client: TestClient, superuser: Engine) -> None:
    tenant = create(client, "tm-a")
    log_in(superuser, tenant, "owner")
    with superuser.begin() as conn:
        conn.execute(
            text("DELETE FROM tenant_settings WHERE tenant_id = :t"), {"t": tenant}
        )
    body = {"retention_messages_days": 90}
    assert client.patch(f"/tenants/{tenant}/settings", json=body).status_code == 404


@pytest.mark.parametrize(
    "assignment",
    [
        "retention_audit_days = 1",
        "voice_recording_enabled = true",
        "tenant_id = tenant_id",
    ],
)
def test_runtime_role_cannot_change_closed_settings(
    client: TestClient, assignment: str
) -> None:
    tenant = create(client, "tm-a")
    engine = create_engine(build_runtime_database_url(api_settings()))
    try:
        with Session(engine) as session:
            set_tenant(session, tenant)
            with pytest.raises(DBAPIError, match="permission denied"):
                session.execute(text(f"UPDATE tenant_settings SET {assignment}"))
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "column",
    [
        "retention_messages_days",
        "retention_widget_sessions_days",
        "retention_ai_traces_days",
        "retention_voice_events_days",
        "retention_audit_days",
    ],
)
def test_database_refuses_zero_days(
    client: TestClient, superuser: Engine, column: str
) -> None:
    tenant = create(client, "tm-a")
    with (
        pytest.raises(IntegrityError, match="check constraint"),
        superuser.begin() as conn,
    ):
        conn.execute(
            text(f"UPDATE tenant_settings SET {column} = 0 WHERE tenant_id = :t"),
            {"t": tenant},
        )


# --- migration 0013 purane data par ---


@pytest.fixture
def old_database(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """Alag database, 0012 par: ek company bina settings, ek apni settings ke saath."""
    admin = create_engine(
        build_database_url(bootstrap_settings()), isolation_level="AUTOCOMMIT"
    )
    with admin.connect() as conn:
        conn.exec_driver_sql("DROP DATABASE IF EXISTS p210_test WITH (FORCE)")
        conn.exec_driver_sql("CREATE DATABASE p210_test")
    monkeypatch.setenv("POSTGRES_DB", "p210_test")
    with maintenance_role_parked(admin):
        provision(bootstrap_settings())
        engine = create_engine(build_database_url(bootstrap_settings()))
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO tenants (slug, name) VALUES ('none', 'x'), ('own', 'x');"
                "INSERT INTO tenant_settings (tenant_id, retention_messages_days) "
                "SELECT id, 77 FROM tenants WHERE slug = 'own'"
            )
        yield engine
        engine.dispose()
        with admin.connect() as conn:
            conn.exec_driver_sql("DROP DATABASE p210_test WITH (FORCE)")
    admin.dispose()


ROWS = text(
    "SELECT t.slug, s.retention_messages_days, s.updated_at FROM tenants t "
    "LEFT JOIN tenant_settings s ON s.tenant_id = t.id ORDER BY t.slug"
)


def owner_settings() -> OwnerSettings:
    return OwnerSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_backfill_adds_missing_rows_and_keeps_existing_ones(
    old_database: Engine,
) -> None:
    with old_database.connect() as conn:
        before = conn.execute(ROWS).all()
    migrate(owner_settings())
    with old_database.connect() as conn:
        after = conn.execute(ROWS).all()
        forced = conn.execute(
            text(
                "SELECT count(*) FROM pg_class WHERE relforcerowsecurity "
                "AND relname IN ('tenants', 'tenant_settings')"
            )
        ).scalar_one()
    assert [row[1] for row in before] == [None, 77]
    assert after[0][1] == 180
    assert after[1] == before[1]
    assert forced == 2


def test_bad_old_value_stops_the_migration_without_changes(
    old_database: Engine,
) -> None:
    with old_database.begin() as conn:
        conn.exec_driver_sql("UPDATE tenant_settings SET retention_audit_days = 0")
    with pytest.raises(IntegrityError, match="tenant_settings_audit_days_check"):
        migrate(owner_settings())
    with old_database.connect() as conn:
        assert conn.execute(ROWS).all()[0][1] is None
        version = conn.execute(text("SELECT version_num FROM alembic_version"))
        assert version.scalar_one() == "0012"


def test_downgrade_keeps_the_settings_rows(old_database: Engine) -> None:
    migrate(owner_settings())
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.downgrade(config, "0012")
    with old_database.connect() as conn:
        assert [row[1] for row in conn.execute(ROWS)] == [180, 77]
