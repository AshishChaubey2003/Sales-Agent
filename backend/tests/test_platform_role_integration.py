"""P2-7a: app_platform aur app_runtime ke haq, aur admin endpoints asli Postgres par."""

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from app.config import BootstrapSettings, Settings
from app.database import dependencies
from app.database.provision import provision
from app.database.session import (
    build_database_url,
    build_platform_database_url,
    build_runtime_database_url,
)
from app.main import app

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

TOKEN = "p" * 40
HEADERS = {"X-Admin-Token": TOKEN}
BODY = {"slug": "pr-new", "name": "New"}
CACHES = (
    dependencies.get_settings,
    dependencies.get_engine,
    dependencies.get_session_factory,
    dependencies.get_platform_session_factory,
)

# Dono roles ke SAARE haq. Naya grant aaye to ye list jaan boojh kar badlo.
BUSINESS_TABLES = (
    "business_profiles",
    "products",
    "services",
    "product_prices",
    "business_hours",
)
# 0015: id, tenant_id, created_at kabhi UPDATE nahi; prices me daam bhi nahi.
BUSINESS_UPDATES = {
    "business_profiles": (
        "display_name",
        "description",
        "timezone",
        "currency",
        "contact_email",
        "contact_phone",
    ),
    "products": (
        "sku",
        "name",
        "description",
        "availability_status",
        "stock_quantity",
        "availability_updated_at",
        "status",
    ),
    "services": (
        "name",
        "description",
        "duration_minutes",
        "requires_booking",
        "status",
    ),
    "product_prices": ("valid_to",),
    "business_hours": ("opens_at", "closes_at", "is_closed"),
}
TABLE_RIGHTS = {
    *(
        ("app_runtime", table, right)
        for table in BUSINESS_TABLES
        for right in ("SELECT", "INSERT")
    ),
    ("app_runtime", "audit_events", "INSERT"),
    ("app_runtime", "memberships", "SELECT"),
    ("app_runtime", "permissions", "SELECT"),
    ("app_runtime", "role_permissions", "SELECT"),
    ("app_runtime", "roles", "SELECT"),
    ("app_runtime", "tenant_settings", "SELECT"),
    ("app_runtime", "tenants", "SELECT"),
    # 0016 (P4): SELECT + INSERT on the eight conversation/lead tables.
    *(
        ("app_runtime", table, right)
        for table in (
            "conversations",
            "messages",
            "conversation_summaries",
            "consent_records",
            "idempotency_keys",
            "leads",
            "lead_events",
            "handoff_events",
            "widget_keys",
        )
        for right in ("SELECT", "INSERT")
    ),
}
AUDIT_COLUMNS = (
    "action",
    "actor_type",
    "actor_user_id",
    "detail",
    "outcome",
    "request_id",
    "resource_id",
    "resource_type",
    "tenant_id",
)
COLUMN_RIGHTS = {
    *(
        ("app_runtime", table, c, "UPDATE")
        for table, columns in BUSINESS_UPDATES.items()
        for c in (*columns, "updated_at")
    ),
    *(("app_runtime", "users", c, "SELECT") for c in ("id", "issuer", "subject")),
    *(
        ("app_platform", "tenants", c, "SELECT")
        for c in ("id", "slug", "name", "status")
    ),
    *(("app_platform", "tenants", c, "INSERT") for c in ("slug", "name")),
    ("app_platform", "tenants", "status", "UPDATE"),
    ("app_platform", "tenant_settings", "tenant_id", "INSERT"),
    *(
        ("app_runtime", "tenant_settings", c, "UPDATE")
        for c in (
            "default_language",
            "retention_messages_days",
            "retention_widget_sessions_days",
            "retention_ai_traces_days",
            "retention_voice_events_days",
            "updated_at",
        )
    ),
    *(("app_platform", "audit_events", c, "INSERT") for c in AUDIT_COLUMNS),
    *(
        ("app_runtime", "security_events", c, "INSERT")
        for c in ("user_id", "target_tenant_id", "permission", "request_id")
    ),
    # 0016 (P4): column-level UPDATE grants for app_runtime.
    *(
        ("app_runtime", "conversations", c, "UPDATE")
        for c in (
            "status",
            "stage",
            "last_seq",
            "summary_up_to_seq",
            "turn_lease_id",
            "turn_lease_until",
            "last_activity_at",
            "updated_at",
            "ended_at",
        )
    ),
    *(
        ("app_runtime", "idempotency_keys", c, "UPDATE")
        for c in ("status", "lease_id", "lease_until", "attempt", "assistant_seq")
    ),
    *(
        ("app_runtime", "leads", c, "UPDATE")
        for c in (
            "status",
            "qualification_status",
            "qualification_data",
            "updated_at",
            "name_ciphertext",
            "email_ciphertext",
            "phone_ciphertext",
            "email_blind_index",
            "phone_blind_index",
            "key_id",
            "blind_index_key_id",
            "anonymized_at",
        )
    ),
    *(
        ("app_runtime", "widget_keys", c, "UPDATE")
        for c in ("public_key", "allowed_origins", "enabled", "updated_at")
    ),
    *(
        ("app_runtime", "handoff_events", c, "UPDATE")
        for c in (
            "status",
            "acknowledged_by_user_id",
            "acknowledged_at",
            "resolved_at",
            "updated_at",
        )
    ),
}


def settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.fixture(scope="module")
def owner_engine() -> Iterator[Engine]:
    owner = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(owner))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def platform_engine() -> Iterator[Engine]:
    engine = create_engine(build_platform_database_url(settings()))
    yield engine
    engine.dispose()


def delete_tenant(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM tenants WHERE slug = 'pr-new'"))


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch, owner_engine: Engine
) -> Iterator[TestClient]:
    """Asli dependencies, koi override nahi."""
    monkeypatch.setenv("PLATFORM_ADMIN_TOKEN", TOKEN)
    for cache in CACHES:
        cache.cache_clear()
    delete_tenant(owner_engine)
    yield TestClient(app)
    delete_tenant(owner_engine)
    for cache in CACHES:
        cache.cache_clear()


def test_both_roles_have_exactly_the_intended_table_rights(
    owner_engine: Engine,
) -> None:
    query = text(
        "SELECT a.grantee::regrole::text, c.relname, a.privilege_type "
        "FROM pg_class c, aclexplode(c.relacl) a "
        "WHERE c.relnamespace = 'public'::regnamespace AND a.grantee IN "
        "('app_runtime'::regrole, 'app_platform'::regrole)"
    )
    with owner_engine.connect() as conn:
        assert {tuple(row) for row in conn.execute(query)} == TABLE_RIGHTS


def test_both_roles_have_exactly_the_intended_column_rights(
    owner_engine: Engine,
) -> None:
    query = text(
        "SELECT x.grantee::regrole::text, c.relname, a.attname, x.privilege_type "
        "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid, "
        "aclexplode(a.attacl) x "
        "WHERE c.relnamespace = 'public'::regnamespace AND x.grantee IN "
        "('app_runtime'::regrole, 'app_platform'::regrole)"
    )
    with owner_engine.connect() as conn:
        assert {tuple(row) for row in conn.execute(query)} == COLUMN_RIGHTS


def test_roles_are_restricted_and_not_members_of_other_roles(
    owner_engine: Engine,
) -> None:
    flags = text(
        "SELECT count(*) FROM pg_roles WHERE rolname IN "
        "('app_runtime', 'app_platform') AND NOT (rolsuper OR rolbypassrls "
        "OR rolcreaterole OR rolcreatedb OR rolreplication)"
    )
    members = text(
        "SELECT count(*) FROM pg_auth_members WHERE member IN "
        "('app_runtime'::regrole, 'app_platform'::regrole)"
    )
    with owner_engine.connect() as conn:
        assert conn.execute(flags).scalar_one() == 2
        assert conn.execute(members).scalar_one() == 0


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE tenants SET name = 'x'",
        "DELETE FROM tenants",
        "INSERT INTO tenants (slug, name, status) VALUES ('pr-x', 'x', 'suspended')",
        "SELECT * FROM tenant_settings",
        "SELECT * FROM users",
        "SELECT * FROM memberships",
        "SELECT * FROM roles",
        "SELECT * FROM audit_events",
        "DELETE FROM audit_events",
        "SELECT * FROM security_events",
        "INSERT INTO security_events (target_tenant_id, permission) "
        "VALUES (gen_random_uuid(), 'x')",
        "SET ROLE app_runtime",
    ],
)
def test_platform_role_can_do_nothing_else(platform_engine: Engine, sql: str) -> None:
    with (
        Session(platform_engine) as session,
        pytest.raises(DBAPIError, match="permission denied"),
    ):
        session.execute(text(sql))


def test_runtime_role_cannot_become_the_platform_role() -> None:
    engine = create_engine(build_runtime_database_url(settings()))
    try:
        with (
            Session(engine) as session,
            pytest.raises(DBAPIError, match="permission denied"),
        ):
            session.execute(text("SET ROLE app_platform"))
    finally:
        engine.dispose()


def test_admin_endpoints_work_with_the_platform_role(client: TestClient) -> None:
    created = client.post("/tenants", json=BODY, headers=HEADERS)
    assert created.status_code == 201
    assert client.post("/tenants", json=BODY, headers=HEADERS).status_code == 409
    found = client.get("/tenants/pr-new", headers=HEADERS)
    assert (found.status_code, found.json()) == (200, created.json())
    assert client.get("/tenants/pr-none", headers=HEADERS).status_code == 404


def assert_only_admin_is_closed(client: TestClient) -> None:
    assert client.post("/tenants", json=BODY, headers=HEADERS).status_code == 503
    assert client.get("/tenants/pr-new", headers=HEADERS).status_code == 503
    assert client.get("/health/db").status_code == 200


def test_missing_platform_password(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_PLATFORM_PASSWORD", "")
    assert_only_admin_is_closed(client)


def test_wrong_platform_password_is_503_and_not_logged(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("APP_PLATFORM_PASSWORD", "wrong-platform-password")
    assert_only_admin_is_closed(client)
    assert "wrong-platform-password" not in caplog.text


def test_provision_without_platform_password_disables_the_login() -> None:
    owner = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    without = owner.model_copy(update={"app_platform_password": SecretStr("")})
    engine = create_engine(build_platform_database_url(settings()))
    try:
        provision(without)
        with pytest.raises(OperationalError):
            engine.connect()
        provision(owner)
        with engine.connect() as conn:
            user = conn.execute(text("SELECT current_user")).scalar_one()
        assert user == "app_platform"
    finally:
        provision(owner)
        engine.dispose()
