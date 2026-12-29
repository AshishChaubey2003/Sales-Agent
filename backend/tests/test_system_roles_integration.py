"""owner, admin aur agent roles: asli Postgres, asli app_runtime role."""

import os
from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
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

ISSUER = "https://roles.invalid"
CLEANUP = (
    "DELETE FROM tenants WHERE slug IN ('sr-a', 'sr-b')",
    "DELETE FROM users WHERE issuer = 'https://roles.invalid'",
)

# Approved table yahan dobara likhi hai (migration se import nahi), taaki
# migration me galti ho to test use pakde.
ALL = {
    "tenant.read",
    "leads.read",
    "tenant_settings.read",
    "tenant_settings.update",
    "members.read",
    "members.manage",
    # 0015 (P3-1)
    "business.read",
    "catalog.manage",
    "business_hours.manage",
    "business_profile.manage",
    # 0016 (P4)
    "sales_brain.chat",
    "conversations.read",
    "conversations.read_all",
    "leads.capture",
    "leads.manage",
}
APPROVED = {
    "owner": ALL,
    "admin": ALL - {"members.manage"},
    "agent": {
        "tenant.read",
        "leads.read",
        "business.read",
        # 0016 (P4): agent chats, reads its own conversations, captures leads.
        "sales_brain.chat",
        "conversations.read",
        "leads.capture",
    },
}

# Har permission ka ek test route. `leads.delete` catalogue me hai hi nahi.
probe = FastAPI()


def _add_route(code: str) -> None:
    @probe.get(f"/{{tenant_id}}/{code}")
    def route(
        access: Annotated[TenantAccess, Depends(require_permission(code))],
    ) -> str:
        return str(access.user_id)


for _code in (*sorted(ALL), "leads.delete"):
    _add_route(_code)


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


@pytest.fixture(scope="module")
def tenants(owner_engine: Engine) -> Iterator[dict[str, UUID]]:
    """Tenant A me har role ka ek user; user ka subject = role ka naam."""
    ids: dict[str, UUID] = {}
    with owner_engine.begin() as conn:
        for statement in CLEANUP:
            conn.execute(text(statement))
        for slug in ("a", "b"):
            ids[slug] = conn.execute(
                text("INSERT INTO tenants (slug, name) VALUES (:s, :s) RETURNING id"),
                {"s": f"sr-{slug}"},
            ).scalar_one()
        for role in APPROVED:
            conn.execute(
                text(
                    "WITH u AS (INSERT INTO users (issuer, subject) "
                    "VALUES (:i, :role) RETURNING id) "
                    "INSERT INTO memberships (tenant_id, user_id, role_id, status) "
                    "SELECT :t, u.id, r.id, 'active' FROM u, roles r "
                    "WHERE r.tenant_id IS NULL AND r.name = :role"
                ),
                {"i": ISSUER, "role": role, "t": ids["a"]},
            )
    yield ids
    with owner_engine.begin() as conn:
        for statement in CLEANUP:
            conn.execute(text(statement))


@pytest.fixture
def as_user(runtime_engine: Engine) -> Iterator[dict[str, str]]:
    """`as_user["name"]` badlo, agli request usi user ki hogi."""
    current = {"name": ""}

    def session() -> Iterator[Session]:
        with Session(runtime_engine) as opened:
            yield opened

    for target in (app, probe):
        target.dependency_overrides[get_session] = session
        target.dependency_overrides[require_user] = lambda: AuthenticatedUser(
            ISSUER, current["name"]
        )
    yield current
    app.dependency_overrides.clear()
    probe.dependency_overrides.clear()


def test_runtime_role_reads_exactly_the_approved_permissions(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, tenants["a"])
        rows = session.execute(
            text(
                "SELECT r.name, p.code FROM roles r "
                "JOIN role_permissions rp ON rp.role_id = r.id "
                "JOIN permissions p ON p.id = rp.permission_id "
                "WHERE r.tenant_id IS NULL"
            )
        ).all()
    found: dict[str, set[str]] = {}
    for name, code in rows:
        found.setdefault(name, set()).add(code)
    assert found == APPROVED


@pytest.mark.parametrize("role", sorted(APPROVED))
@pytest.mark.parametrize("code", [*sorted(ALL), "leads.delete"])
def test_role_gets_only_its_permissions(
    as_user: dict[str, str], tenants: dict[str, UUID], role: str, code: str
) -> None:
    as_user["name"] = role
    status = TestClient(probe).get(f"/{tenants['a']}/{code}").status_code
    assert status == (200 if code in APPROVED[role] else 403)
    # Wahi user dusre tenant me kuch nahi kar sakta.
    assert TestClient(probe).get(f"/{tenants['b']}/{code}").status_code == 403


@pytest.mark.parametrize(("role", "status"), [("admin", 404), ("agent", 403)])
def test_settings_endpoint(
    as_user: dict[str, str], tenants: dict[str, UUID], role: str, status: int
) -> None:
    # 404 = permission mili, par is test tenant ki settings row nahi hai.
    as_user["name"] = role
    response = TestClient(app).get(f"/tenants/{tenants['a']}/settings")
    assert response.status_code == status


def test_nobody_can_be_promoted_through_the_api_role(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, tenants["a"])
        with pytest.raises(DBAPIError, match="permission denied"):
            session.execute(
                text(
                    "UPDATE memberships SET role_id = (SELECT id FROM roles "
                    "WHERE tenant_id IS NULL AND name = 'owner')"
                )
            )


def test_role_of_another_tenant_cannot_be_assigned(
    owner_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with owner_engine.connect() as conn:
        transaction = conn.begin()
        role_b = conn.execute(
            text("INSERT INTO roles (tenant_id, name) VALUES (:t, 'x') RETURNING id"),
            {"t": tenants["b"]},
        ).scalar_one()
        with pytest.raises(IntegrityError, match="another tenant"):
            conn.execute(
                text("UPDATE memberships SET role_id = :r WHERE tenant_id = :t"),
                {"r": role_b, "t": tenants["a"]},
            )
        transaction.rollback()
