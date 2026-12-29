import os
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.config import BootstrapSettings, Settings
from app.database.session import build_database_url, build_runtime_database_url
from app.database.tenant_context import set_tenant

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

CLEANUP = (
    "DELETE FROM tenants WHERE slug IN ('id-a', 'id-b')",
    "DELETE FROM users WHERE issuer = 'https://test.invalid'",
    "DELETE FROM roles WHERE tenant_id IS NULL AND name = 'test-system-role'",
)
INSERT_MEMBERSHIP = (
    "INSERT INTO memberships (tenant_id, user_id, role_id, status) "
    "VALUES (:tenant, :user, :role, 'active') RETURNING id"
)


@dataclass
class Data:
    tenant_a: UUID
    tenant_b: UUID
    user_a: UUID
    user_b: UUID
    user_free: UUID
    role_a: UUID
    role_b: UUID
    system_role: UUID


@pytest.fixture(scope="module")
def owner_engine() -> Iterator[Engine]:
    settings = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime_engine() -> Iterator[Engine]:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_runtime_database_url(settings))
    yield engine
    engine.dispose()


def _one(conn: Connection, sql: str, **params: object) -> UUID:
    return conn.execute(text(sql), params).scalar_one()


@pytest.fixture(scope="module")
def data(owner_engine: Engine) -> Iterator[Data]:
    tenant_sql = "INSERT INTO tenants (slug, name) VALUES (:s, :s) RETURNING id"
    user_sql = (
        "INSERT INTO users (issuer, subject) "
        "VALUES ('https://test.invalid', :s) RETURNING id"
    )
    role_sql = "INSERT INTO roles (tenant_id, name) VALUES (:t, :n) RETURNING id"
    with owner_engine.begin() as conn:
        for statement in CLEANUP:
            conn.execute(text(statement))
        tenant_a = _one(conn, tenant_sql, s="id-a")
        tenant_b = _one(conn, tenant_sql, s="id-b")
        data = Data(
            tenant_a=tenant_a,
            tenant_b=tenant_b,
            user_a=_one(conn, user_sql, s="a"),
            user_b=_one(conn, user_sql, s="b"),
            user_free=_one(conn, user_sql, s="free"),
            role_a=_one(conn, role_sql, t=tenant_a, n="agent"),
            role_b=_one(conn, role_sql, t=tenant_b, n="agent"),
            system_role=_one(conn, role_sql, t=None, n="test-system-role"),
        )
        for tenant, user, role in (
            (tenant_a, data.user_a, data.role_a),
            (tenant_b, data.user_b, data.role_b),
        ):
            conn.execute(
                text(INSERT_MEMBERSHIP), {"tenant": tenant, "user": user, "role": role}
            )
        conn.execute(
            text(
                "INSERT INTO role_permissions (role_id, permission_id) "
                "SELECT r, p.id FROM unnest(CAST(:roles AS uuid[])) AS r, "
                "permissions p WHERE p.code = 'tenant.read'"
            ),
            {"roles": [data.role_a, data.role_b, data.system_role]},
        )
    yield data
    with owner_engine.begin() as conn:
        for statement in CLEANUP:
            conn.execute(text(statement))


def _rows(session: Session, sql: str) -> set[UUID | None]:
    return set(session.execute(text(sql)).scalars().all())


# None = system role. 0008 se runtime inhe padh sakta hai, dusre tenant ke nahi.
OWN_OR_SYSTEM = (
    "SELECT tenant_id FROM roles",
    "SELECT r.tenant_id FROM role_permissions rp "
    "LEFT JOIN roles r ON r.id = rp.role_id",
)


def test_tenant_sees_only_its_own_memberships(
    runtime_engine: Engine, data: Data
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, data.tenant_a)
        rows = _rows(session, "SELECT tenant_id FROM memberships")
        assert rows == {data.tenant_a}


@pytest.mark.parametrize("sql", OWN_OR_SYSTEM)
def test_tenant_sees_its_own_and_system_roles(
    runtime_engine: Engine, data: Data, sql: str
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, data.tenant_a)
        assert _rows(session, sql) == {data.tenant_a, None}


@pytest.mark.parametrize("table", ["memberships", "roles", "role_permissions"])
def test_no_tenant_context_sees_nothing(
    runtime_engine: Engine, data: Data, table: str
) -> None:
    with Session(runtime_engine) as session:
        assert session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM users",
        "DELETE FROM memberships",
        "UPDATE memberships SET status = 'active'",
        "UPDATE roles SET name = 'x'",
        "DELETE FROM role_permissions",
        "INSERT INTO permissions (code) VALUES ('evil.all')",
    ],
)
def test_runtime_cannot_read_users_or_write_identity_tables(
    runtime_engine: Engine, data: Data, sql: str
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, data.tenant_a)
        with pytest.raises(DBAPIError, match="permission denied"):
            session.execute(text(sql))


def test_rls_blocks_cross_tenant_write_even_with_a_grant(
    owner_engine: Engine, data: Data
) -> None:
    """Grant transaction ke andar diya jata hai aur rollback ho jata hai."""
    with owner_engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(text("GRANT INSERT, UPDATE ON memberships, roles TO app_runtime"))
        conn.execute(text("SET LOCAL ROLE app_runtime"))
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"),
            {"t": str(data.tenant_a)},
        )
        changed = conn.execute(
            text("UPDATE memberships SET status = 'suspended' WHERE tenant_id = :t"),
            {"t": data.tenant_b},
        )
        assert changed.rowcount == 0
        with pytest.raises(DBAPIError, match="row-level security"):
            conn.execute(
                text("INSERT INTO roles (tenant_id, name) VALUES (:t, 'intruder')"),
                {"t": data.tenant_b},
            )
        transaction.rollback()


def test_cross_tenant_role_is_refused(owner_engine: Engine, data: Data) -> None:
    with (
        pytest.raises(IntegrityError, match="another tenant"),
        owner_engine.begin() as conn,
    ):
        conn.execute(
            text(INSERT_MEMBERSHIP),
            {"tenant": data.tenant_a, "user": data.user_free, "role": data.role_b},
        )


def test_changing_a_membership_to_another_tenants_role_is_refused(
    owner_engine: Engine, data: Data
) -> None:
    with (
        pytest.raises(IntegrityError, match="another tenant"),
        owner_engine.begin() as conn,
    ):
        conn.execute(
            text("UPDATE memberships SET role_id = :r WHERE tenant_id = :t"),
            {"r": data.role_b, "t": data.tenant_a},
        )


def test_system_role_can_be_assigned(owner_engine: Engine, data: Data) -> None:
    with owner_engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(
            text(INSERT_MEMBERSHIP),
            {"tenant": data.tenant_a, "user": data.user_free, "role": data.system_role},
        )
        transaction.rollback()


def test_role_tenant_cannot_be_changed(owner_engine: Engine, data: Data) -> None:
    with (
        pytest.raises(IntegrityError, match="cannot be changed"),
        owner_engine.begin() as conn,
    ):
        conn.execute(
            text("UPDATE roles SET tenant_id = :t WHERE id = :r"),
            {"t": data.tenant_b, "r": data.role_a},
        )


def test_duplicate_membership_and_role_name_are_refused(
    owner_engine: Engine, data: Data
) -> None:
    with (
        pytest.raises(IntegrityError, match="memberships_tenant_user_key"),
        owner_engine.begin() as conn,
    ):
        conn.execute(
            text(INSERT_MEMBERSHIP),
            {"tenant": data.tenant_a, "user": data.user_a, "role": data.role_a},
        )
    with (
        pytest.raises(IntegrityError, match="roles_tenant_name_key"),
        owner_engine.begin() as conn,
    ):
        conn.execute(text("INSERT INTO roles (name) VALUES ('test-system-role')"))


def test_every_table_with_tenant_id_has_forced_rls_and_a_policy(
    owner_engine: Engine,
) -> None:
    """Schema lint: naya tenant table bina RLS ke CI me pakda jaye."""
    query = text(
        "SELECT c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' "
        "AND NOT a.attisdropped "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT ("
        "c.relrowsecurity AND c.relforcerowsecurity AND EXISTS "
        "(SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid))"
    )
    with owner_engine.connect() as conn:
        assert list(conn.execute(query).scalars()) == []
