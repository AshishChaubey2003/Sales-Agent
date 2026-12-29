import os
from collections.abc import Iterator
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import MigrationSettings, Settings
from app.database.session import (
    build_database_url,
    build_platform_database_url,
    build_runtime_database_url,
)
from app.database.tenant_context import set_tenant

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

INSERT_TENANT = "INSERT INTO tenants (slug, name) VALUES (:slug, :slug) RETURNING id"
DELETE_TENANTS = "DELETE FROM tenants WHERE slug IN ('ten-a', 'ten-b', 'ten-new')"
SELECT_SLUGS = "SELECT slug FROM tenants WHERE slug IN ('ten-a', 'ten-b') ORDER BY slug"
SET_OLD_FLAG = "SELECT set_config('app.platform_admin', 'on', true)"


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.fixture(scope="module")
def owner_engine() -> Iterator[Engine]:
    owner_settings = MigrationSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(owner_settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime_engine(settings: Settings) -> Iterator[Engine]:
    engine = create_engine(build_runtime_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def platform_engine(settings: Settings) -> Iterator[Engine]:
    engine = create_engine(build_platform_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def tenants(owner_engine: Engine) -> Iterator[dict[str, UUID]]:
    """Owner role se do test tenants banata hai, aur end me hata deta hai."""
    ids: dict[str, UUID] = {}
    with owner_engine.begin() as conn:
        conn.execute(text(DELETE_TENANTS))
        for slug in ("ten-a", "ten-b"):
            ids[slug] = conn.execute(text(INSERT_TENANT), {"slug": slug}).scalar_one()
    yield ids
    with owner_engine.begin() as conn:
        conn.execute(text(DELETE_TENANTS))


def visible_slugs(session: Session) -> list[str]:
    return list(session.execute(text(SELECT_SLUGS)).scalars().all())


def test_no_context_sees_no_tenants(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        assert visible_slugs(session) == []


def test_tenant_context_sees_only_its_own_tenant(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, tenants["ten-a"])
        assert visible_slugs(session) == ["ten-a"]


def test_platform_role_sees_all_tenants(
    platform_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(platform_engine) as session:
        assert visible_slugs(session) == ["ten-a", "ten-b"]


def test_old_admin_flag_gives_the_runtime_role_nothing(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        session.execute(text(SET_OLD_FLAG))
        assert visible_slugs(session) == []
        with pytest.raises(DBAPIError, match="permission denied"):
            session.execute(text(INSERT_TENANT), {"slug": "ten-new"})


def test_tenant_context_cannot_create_tenants(
    runtime_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, tenants["ten-a"])
        with pytest.raises(DBAPIError, match="permission denied"):
            session.execute(text(INSERT_TENANT), {"slug": "ten-new"})


def test_platform_role_can_create_a_tenant(
    platform_engine: Engine, tenants: dict[str, UUID]
) -> None:
    with Session(platform_engine) as session:
        new_id = session.execute(text(INSERT_TENANT), {"slug": "ten-new"}).scalar_one()
        assert new_id is not None
        session.rollback()  # kuch save nahi hota
