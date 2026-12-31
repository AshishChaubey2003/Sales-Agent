"""Pehla owner, asli PostgreSQL par: row sach me bani, aur sirf ek tenant me."""

import os
from collections.abc import Iterator
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from app.config import BootstrapSettings, Settings
from app.database.session import build_database_url, build_runtime_database_url
from app.database.tenant_context import set_tenant
from app.ops.first_owner import grant_owner, other_owner_exists
from app.ops.keycloak_admin import OpsError

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)
ISSUER = "https://first-owner.invalid"


@pytest.fixture
def engine() -> Iterator[Engine]:
    settings = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture
def tenants(engine: Engine) -> Iterator[tuple[UUID, UUID]]:
    # audit_events append-only hai aur tenant delete par uski rows reh jaati hain.
    clean = (
        "DELETE FROM tenants WHERE slug IN ('first-a', 'first-b')",
        f"DELETE FROM users WHERE issuer = '{ISSUER}'",
    )
    with engine.begin() as conn:
        for statement in clean:
            conn.execute(text(statement))
        made = [
            conn.execute(
                text("INSERT INTO tenants (slug, name) VALUES (:s, :s) RETURNING id"),
                {"s": slug},
            ).scalar_one()
            for slug in ("first-a", "first-b")
        ]
    yield made[0], made[1]
    with engine.begin() as conn:
        for statement in clean:
            conn.execute(text(statement))


def test_owner_is_really_saved_once_and_only_in_one_tenant(
    engine: Engine, tenants: tuple[UUID, UUID]
) -> None:
    first, second = tenants
    with Session(engine) as session:
        assert not other_owner_exists(session, first, ISSUER, None)
        assert grant_owner(session, first, ISSUER, "me") is True
        assert grant_owner(session, first, ISSUER, "me") is False
        assert other_owner_exists(session, first, ISSUER, "someone-else")
        assert not other_owner_exists(session, first, ISSUER, "me")
        assert not other_owner_exists(session, second, ISSUER, "someone-else")
        session.rollback()
        audits = session.execute(
            text(
                "SELECT count(*) FROM audit_events WHERE tenant_id = :t "
                "AND action = 'membership.first_owner'"
            ),
            {"t": first},
        ).scalar_one()
        assert audits == 1

    # Jaise API dekhti hai: app_runtime, RLS ke saath.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    runtime = create_engine(build_runtime_database_url(settings))
    seen = []
    with Session(runtime) as session:
        for tenant in tenants:
            set_tenant(session, tenant)
            seen.append(
                session.execute(
                    text(
                        "SELECT r.name, m.status FROM memberships m "
                        "JOIN roles r ON r.id = m.role_id"
                    )
                ).all()
            )
            session.rollback()
    runtime.dispose()
    assert seen == [[("owner", "active")], []]


def test_changed_membership_is_not_silently_turned_back(
    engine: Engine, tenants: tuple[UUID, UUID]
) -> None:
    with Session(engine) as session:
        grant_owner(session, tenants[0], ISSUER, "me")
        session.execute(
            text("UPDATE memberships SET status = 'suspended' WHERE tenant_id = :t"),
            {"t": tenants[0]},
        )
        session.commit()
        with pytest.raises(OpsError, match="suspended"):
            grant_owner(session, tenants[0], ISSUER, "me")


def test_missing_owner_role_is_an_error_not_a_success(
    engine: Engine, tenants: tuple[UUID, UUID]
) -> None:
    """app_owner jaisa login jo system role nahi dekh sakta: 0 rows = galti."""
    with Session(engine) as session:
        # Sirf isi transaction me; grant_owner ka rollback naam wapas le aata hai.
        session.execute(
            text(
                "UPDATE roles SET name = 'owner-away' "
                "WHERE tenant_id IS NULL AND name = 'owner'"
            )
        )
        with pytest.raises(OpsError, match="no access was granted"):
            grant_owner(session, tenants[0], ISSUER, "me")
