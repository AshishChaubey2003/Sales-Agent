import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import MigrationSettings, Settings
from app.database.audit import record_audit_event
from app.database.session import build_database_url, build_runtime_database_url
from app.database.tenant_context import set_tenant

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

# Audit rows kabhi hat nahi sakti, isliye har test rollback karta hai.
INSERT_ROW = (
    "INSERT INTO audit_events "
    "(tenant_id, actor_type, action, resource_type, outcome) "
    "VALUES (:tenant_id, 'system', 'test.event', 'test', 'success')"
)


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


def assert_runtime_denied(engine: Engine, sql: str) -> None:
    """Runtime role se sql chalao: 'permission denied' aana chahiye."""
    with (
        Session(engine) as session,
        pytest.raises(DBAPIError, match="permission denied"),
    ):
        session.execute(text(sql))


def assert_owner_blocked(engine: Engine, sql: str) -> None:
    """Owner (superuser) bhi trigger se nahi bach sakta. Phir rollback hota hai."""
    conn = engine.connect()
    try:
        conn.execute(text(INSERT_ROW), {"tenant_id": uuid4()})
        with pytest.raises(DBAPIError, match="append-only"):
            conn.execute(text(sql))
    finally:
        conn.rollback()
        conn.close()


def test_runtime_can_insert_audit_for_its_own_tenant(runtime_engine: Engine) -> None:
    tenant_id = uuid4()
    with Session(runtime_engine) as session:
        set_tenant(session, tenant_id)
        record_audit_event(
            session,
            tenant_id=tenant_id,
            actor_type="system",
            action="test.event",
            resource_type="test",
        )
        session.rollback()


def test_runtime_cannot_insert_audit_for_another_tenant(runtime_engine: Engine) -> None:
    with Session(runtime_engine) as session:
        set_tenant(session, uuid4())
        with pytest.raises(DBAPIError, match="row-level security"):
            session.execute(text(INSERT_ROW), {"tenant_id": uuid4()})


def test_runtime_cannot_read_audit_events(runtime_engine: Engine) -> None:
    assert_runtime_denied(runtime_engine, "SELECT count(*) FROM audit_events")


def test_runtime_cannot_update_audit_events(runtime_engine: Engine) -> None:
    assert_runtime_denied(runtime_engine, "UPDATE audit_events SET action = 'x'")


def test_runtime_cannot_delete_audit_events(runtime_engine: Engine) -> None:
    assert_runtime_denied(runtime_engine, "DELETE FROM audit_events")


def test_runtime_cannot_truncate_audit_events(runtime_engine: Engine) -> None:
    assert_runtime_denied(runtime_engine, "TRUNCATE audit_events")


def test_owner_cannot_update_audit_events(owner_engine: Engine) -> None:
    assert_owner_blocked(owner_engine, "UPDATE audit_events SET action = 'tampered'")


def test_owner_cannot_delete_audit_events(owner_engine: Engine) -> None:
    assert_owner_blocked(owner_engine, "DELETE FROM audit_events")


def test_owner_cannot_truncate_audit_events(owner_engine: Engine) -> None:
    assert_owner_blocked(owner_engine, "TRUNCATE audit_events")
