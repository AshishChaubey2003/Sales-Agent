import os
from collections.abc import Iterator
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import BootstrapSettings, Settings
from app.database.session import build_database_url, build_runtime_database_url
from app.database.tenant_context import set_tenant

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

INSERT_TENANT = "INSERT INTO tenants (slug, name) VALUES (:slug, :slug) RETURNING id"
INSERT_SETTINGS = "INSERT INTO tenant_settings (tenant_id) VALUES (:id)"
DELETE_TENANTS = "DELETE FROM tenants WHERE slug IN ('it-a', 'it-b', 'it-c')"
COUNT_SETTINGS = "SELECT count(*) FROM tenant_settings"
SELECT_OWNERS = "SELECT tenant_id FROM tenant_settings"
ROLE_FLAGS = "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'app_runtime'"
UPDATE_OTHER = (
    "UPDATE tenant_settings SET default_language = 'hi' "
    "WHERE tenant_id = :id RETURNING tenant_id"
)


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.fixture(scope="module")
def owner_engine() -> Iterator[Engine]:
    owner_settings = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(owner_settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime_engine(settings: Settings) -> Iterator[Engine]:
    engine = create_engine(build_runtime_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def tenants(owner_engine: Engine) -> Iterator[dict[str, UUID]]:
    """Owner role se 3 test tenants banata hai (A, B, C). B aur A ki settings hain."""
    ids: dict[str, UUID] = {}
    with owner_engine.begin() as conn:
        conn.execute(text(DELETE_TENANTS))
        for slug in ("it-a", "it-b", "it-c"):
            ids[slug] = conn.execute(text(INSERT_TENANT), {"slug": slug}).scalar_one()
        for slug in ("it-a", "it-b"):
            conn.execute(text(INSERT_SETTINGS), {"id": ids[slug]})
    yield ids
    with owner_engine.begin() as conn:
        conn.execute(text(DELETE_TENANTS))


def test_runtime_role_cannot_bypass_rls(owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        row = conn.execute(text(ROLE_FLAGS)).one()
    assert row.rolsuper is False
    assert row.rolbypassrls is False


def test_no_tenant_context_sees_no_rows(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        assert session.execute(text(COUNT_SETTINGS)).scalar_one() == 0


def test_tenant_sees_only_its_own_rows(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, tenants["it-a"])
        owners = session.execute(text(SELECT_OWNERS)).scalars().all()
    assert owners == [tenants["it-a"]]


def test_tenant_cannot_update_another_tenants_row(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, tenants["it-a"])
        rows = session.execute(text(UPDATE_OTHER), {"id": tenants["it-b"]}).all()
    assert rows == []


def test_tenant_cannot_insert_for_another_tenant(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, tenants["it-a"])
        # 0013 se app_runtime settings bana hi nahi sakta. app_platform ke liye
        # yahi jaanch test_tenant_management_integration.py me hai.
        with pytest.raises(DBAPIError, match="permission denied"):
            session.execute(text(INSERT_SETTINGS), {"id": tenants["it-c"]})


def test_tenant_context_does_not_leak_to_next_transaction(
    settings: Settings, tenants: dict[str, UUID]
) -> None:
    # pool_size=1: dono sessions ko zaroor wahi connection milta hai.
    engine = create_engine(
        build_runtime_database_url(settings), pool_size=1, max_overflow=0
    )
    try:
        with Session(engine) as first:
            set_tenant(first, tenants["it-a"])
            assert first.execute(text(COUNT_SETTINGS)).scalar_one() == 1
            first.commit()
        with Session(engine) as second:
            assert second.execute(text(COUNT_SETTINGS)).scalar_one() == 0
    finally:
        engine.dispose()
