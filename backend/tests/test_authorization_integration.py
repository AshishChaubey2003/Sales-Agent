"""P2-6: asli Postgres par, asli app_runtime role se, poori request ki jaanch."""

import os
from collections.abc import Iterator
from typing import Annotated
from uuid import UUID, uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.auth.authorization import TenantAccess, require_permission
from app.auth.dependencies import require_user
from app.auth.tokens import AuthenticatedUser
from app.config import BootstrapSettings, Settings
from app.database.dependencies import get_session
from app.database.session import build_database_url, build_runtime_database_url
from app.database.tenant_context import set_tenant
from app.main import app

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

ISSUER = "https://authz.invalid"
CLEANUP = (
    "DELETE FROM tenants WHERE slug IN ('az-a', 'az-b', 'az-off')",
    "DELETE FROM users WHERE issuer = 'https://authz.invalid'",
    "DELETE FROM roles WHERE tenant_id IS NULL AND name = 'az-system'",
)

# Chhoti test app: `leads.read` ka asli endpoint abhi nahi bana.
leads_app = FastAPI()


@leads_app.get("/tenants/{tenant_id}/leads")
def list_leads(
    access: Annotated[TenantAccess, Depends(require_permission("leads.read"))],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, list[str]]:
    # Jaan boojh kar WHERE nahi: RLS hi dusre tenant ko rokti hai.
    rows = session.execute(text("SELECT tenant_id FROM memberships")).scalars()
    return {"tenants": sorted({str(row) for row in rows})}


@pytest.fixture(scope="module")
def owner_engine() -> Iterator[Engine]:
    settings = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime_engine() -> Iterator[Engine]:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    # Ek hi connection: har request wahi connection dobara use karti hai.
    url = build_runtime_database_url(settings)
    engine = create_engine(url, pool_size=1, max_overflow=0)
    yield engine
    engine.dispose()


def _one(conn: Connection, sql: str, **params: object) -> UUID:
    return conn.execute(text(sql), params).scalar_one()


@pytest.fixture(scope="module")
def ids(owner_engine: Engine) -> Iterator[dict[str, UUID]]:
    ids: dict[str, UUID] = {}
    with owner_engine.begin() as conn:
        for statement in CLEANUP:
            conn.execute(text(statement))
        for slug, status in (("a", "active"), ("b", "active"), ("off", "suspended")):
            ids[slug] = _one(
                conn,
                "INSERT INTO tenants (slug, name, status) "
                "VALUES (:s, :s, :status) RETURNING id",
                s=f"az-{slug}",
                status=status,
            )
            conn.execute(
                text("INSERT INTO tenant_settings (tenant_id) VALUES (:t)"),
                {"t": ids[slug]},
            )
        # role naam -> (tenant, permissions)
        roles: dict[str, tuple[UUID | None, list[str]]] = {
            "system": (None, ["tenant_settings.read"]),
            "leads-a": (ids["a"], ["leads.read"]),
            "empty-a": (ids["a"], []),
            "full-b": (ids["b"], ["leads.read", "tenant_settings.read"]),
        }
        for name, (tenant, codes) in roles.items():
            role_name = "az-system" if tenant is None else name
            ids[name] = _one(
                conn,
                "INSERT INTO roles (tenant_id, name) VALUES (:t, :n) RETURNING id",
                t=tenant,
                n=role_name,
            )
            conn.execute(
                text(
                    "INSERT INTO role_permissions (role_id, permission_id) "
                    "SELECT :r, id FROM permissions WHERE code = ANY(:codes)"
                ),
                {"r": ids[name], "codes": codes},
            )
        members = (
            ("sys-a", "a", "system", "active"),
            ("agent-a", "a", "leads-a", "active"),
            ("norights-a", "a", "empty-a", "active"),
            ("invited-a", "a", "system", "invited"),
            ("suspended-a", "a", "system", "suspended"),
            ("full-b-user", "b", "full-b", "active"),
            ("off-user", "off", "system", "active"),
            # Do tenants, alag role: a me sirf leads, b me sab.
            ("both", "a", "leads-a", "active"),
            ("both", "b", "full-b", "active"),
        )
        for subject, tenant_key, role, status in members:
            if subject not in ids:
                ids[subject] = _one(
                    conn,
                    "INSERT INTO users (issuer, subject) VALUES (:i, :s) RETURNING id",
                    i=ISSUER,
                    s=subject,
                )
            conn.execute(
                text(
                    "INSERT INTO memberships (tenant_id, user_id, role_id, status) "
                    "VALUES (:t, :u, :r, :status)"
                ),
                {
                    "t": ids[tenant_key],
                    "u": ids[subject],
                    "r": ids[role],
                    "status": status,
                },
            )
    yield ids
    with owner_engine.begin() as conn:
        for statement in CLEANUP:
            conn.execute(text(statement))


class Caller:
    """Token ki jaanch P2-5 ke tests me hai; yahan user seedha set karte hain."""

    def __init__(self, engine: Engine) -> None:
        self.user = AuthenticatedUser(ISSUER, "nobody")

        def session() -> Iterator[Session]:
            with Session(engine) as opened:
                yield opened

        for target in (app, leads_app):
            target.dependency_overrides[get_session] = session
            target.dependency_overrides[require_user] = lambda: self.user

    def settings(self, subject: str, tenant: UUID, issuer: str = ISSUER) -> int:
        self.user = AuthenticatedUser(issuer, subject)
        return TestClient(app).get(f"/tenants/{tenant}/settings").status_code

    def leads(self, subject: str, tenant: UUID) -> tuple[int, dict[str, object]]:
        self.user = AuthenticatedUser(ISSUER, subject)
        response = TestClient(leads_app).get(f"/tenants/{tenant}/leads")
        return response.status_code, response.json()


@pytest.fixture
def caller(runtime_engine: Engine, ids: dict[str, UUID]) -> Iterator[Caller]:
    yield Caller(runtime_engine)
    app.dependency_overrides.clear()
    leads_app.dependency_overrides.clear()


def test_system_role_gives_its_permission(caller: Caller, ids: dict[str, UUID]) -> None:
    assert caller.settings("sys-a", ids["a"]) == 200


def test_tenant_role_gives_only_its_own_permission(
    caller: Caller, ids: dict[str, UUID]
) -> None:
    assert caller.leads("agent-a", ids["a"]) == (200, {"tenants": [str(ids["a"])]})
    assert caller.settings("agent-a", ids["a"]) == 403


@pytest.mark.parametrize(
    ("subject", "tenant"),
    [
        ("nobody", "a"),  # users me row nahi
        ("invited-a", "a"),
        ("suspended-a", "a"),
        ("norights-a", "a"),
        ("sys-a", "b"),  # dusra tenant
        ("full-b-user", "a"),
        ("off-user", "off"),  # tenant suspended
    ],
)
def test_denied(
    caller: Caller, ids: dict[str, UUID], subject: str, tenant: str
) -> None:
    assert caller.settings(subject, ids[tenant]) == 403


def test_same_subject_from_another_issuer_is_denied(
    caller: Caller, ids: dict[str, UUID]
) -> None:
    assert caller.settings("sys-a", ids["a"], issuer="https://evil.invalid") == 403


def test_unknown_tenant_looks_like_a_forbidden_one(
    caller: Caller, ids: dict[str, UUID]
) -> None:
    unknown = caller.leads("agent-a", uuid4())
    forbidden = caller.leads("agent-a", ids["b"])
    assert unknown == forbidden == (403, {"detail": "Access denied"})


def test_permission_from_one_tenant_does_not_work_in_another(
    caller: Caller, ids: dict[str, UUID]
) -> None:
    assert caller.settings("both", ids["b"]) == 200
    assert caller.settings("both", ids["a"]) == 403


def test_context_does_not_leak_through_a_pooled_connection(
    caller: Caller, runtime_engine: Engine, ids: dict[str, UUID]
) -> None:
    for tenant in ("a", "b", "a"):
        assert caller.leads("both", ids[tenant]) == (
            200,
            {"tenants": [str(ids[tenant])]},
        )
    assert caller.leads("agent-a", ids["b"])[0] == 403
    with Session(runtime_engine) as session:
        count = "SELECT count(*) FROM memberships"
        assert session.execute(text(count)).scalar_one() == 0


def test_suspending_a_membership_works_at_once(
    caller: Caller, owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    update = text("UPDATE memberships SET status = :s WHERE user_id = :u")
    assert caller.settings("sys-a", ids["a"]) == 200
    with owner_engine.begin() as conn:
        conn.execute(update, {"s": "suspended", "u": ids["sys-a"]})
    try:
        assert caller.settings("sys-a", ids["a"]) == 403
    finally:
        with owner_engine.begin() as conn:
            conn.execute(update, {"s": "active", "u": ids["sys-a"]})


def test_missing_settings_row_is_404(
    caller: Caller, owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    with owner_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM tenant_settings WHERE tenant_id = :t"), {"t": ids["b"]}
        )
    assert caller.settings("full-b-user", ids["b"]) == 404


def test_missing_token_is_401(ids: dict[str, UUID]) -> None:
    from app.auth.dependencies import get_token_verifier
    from app.auth.tokens import JwksCache, TokenVerifier

    verifier = TokenVerifier(ISSUER, "x", JwksCache("http://keys.invalid"))
    app.dependency_overrides[get_token_verifier] = lambda: verifier
    try:
        response = TestClient(app).get(f"/tenants/{ids['a']}/settings")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 401


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO roles (tenant_id, name) VALUES (NULL, 'evil')",
        "UPDATE roles SET name = 'evil' WHERE tenant_id IS NULL",
        "DELETE FROM roles WHERE tenant_id IS NULL",
        "INSERT INTO role_permissions SELECT r.id, p.id FROM roles r, permissions p",
        "UPDATE role_permissions SET role_id = role_id",
        "DELETE FROM permissions",
        "UPDATE permissions SET code = 'x'",
        "INSERT INTO memberships (tenant_id, user_id, role_id) "
        "SELECT tenant_id, user_id, role_id FROM memberships",
        "INSERT INTO users (issuer, subject) VALUES ('x', 'y')",
        "SELECT email_ciphertext FROM users",
        "SELECT email_blind_index FROM users",
    ],
)
def test_runtime_role_has_no_extra_rights(
    runtime_engine: Engine, ids: dict[str, UUID], sql: str
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, ids["a"])
        with pytest.raises(DBAPIError, match="permission denied"):
            session.execute(text(sql))


def test_rls_protects_system_roles_even_with_write_grants(
    owner_engine: Engine, ids: dict[str, UUID]
) -> None:
    """Kal write grant mil bhi jaye to policies system role ko bachati hain."""
    with owner_engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(
            text(
                "GRANT INSERT, UPDATE, DELETE ON roles, role_permissions TO app_runtime"
            )
        )
        conn.execute(text("SET LOCAL ROLE app_runtime"))
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(ids["a"])}
        )
        role = {"r": ids["system"]}
        for sql in (
            "UPDATE roles SET name = 'evil' WHERE id = :r",
            "DELETE FROM roles WHERE id = :r",
            "DELETE FROM role_permissions WHERE role_id = :r",
        ):
            assert conn.execute(text(sql), role).rowcount == 0
        with pytest.raises(DBAPIError, match="row-level security"):
            conn.execute(
                text(
                    "INSERT INTO role_permissions (role_id, permission_id) "
                    "SELECT :r, id FROM permissions WHERE code = 'members.manage'"
                ),
                role,
            )
        transaction.rollback()
