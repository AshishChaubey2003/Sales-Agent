"""P2-9: purane audit_events ka purge, asli Postgres par, app_maintenance ke saath."""

import logging
import os
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from app.config import BootstrapSettings, MaintenanceSettings, OwnerSettings
from app.database import purge_audit
from app.database.purge_audit import PurgeError, purge
from app.database.session import (
    build_database_url,
    build_maintenance_database_url,
    build_owner_database_url,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

APPEND_ONLY = "audit_events is append-only"

# app_maintenance ke SAARE haq. Naya grant aaye to ye list jaan boojh kar badlo.
TABLE_RIGHTS = {
    ("app_maintenance", "audit_events", "DELETE"),
    # 0016 (P4): purge doors delete these append-only / expiring rows.
    *(
        ("app_maintenance", t, "DELETE")
        for t in (
            "messages",
            "conversation_summaries",
            "handoff_events",
            "lead_events",
            "idempotency_keys",
        )
    ),
}
COLUMN_RIGHTS = {
    *(("tenants", c, "SELECT") for c in ("id", "status")),
    *(("tenant_settings", c, "SELECT") for c in ("tenant_id", "retention_audit_days")),
    *(("audit_events", c, "SELECT") for c in ("id", "tenant_id", "created_at")),
    *(
        ("audit_events", c, "INSERT")
        for c in (
            "tenant_id",
            "actor_type",
            "actor_user_id",
            "action",
            "resource_type",
            "resource_id",
            "outcome",
            "request_id",
            "detail",
        )
    ),
    # 0016 (P4): retention needs the per-tenant message retention.
    ("tenant_settings", "retention_messages_days", "SELECT"),
    # conversations: read the cutoff columns, write the purged stub.
    *(
        ("conversations", c, "SELECT")
        for c in (
            "id",
            "tenant_id",
            "status",
            "last_activity_at",
            "expires_at",
            "purged_at",
        )
    ),
    *(
        ("conversations", c, "UPDATE")
        for c in (
            "status",
            "purged_at",
            "ended_at",
            "turn_lease_id",
            "turn_lease_until",
            "updated_at",
        )
    ),
    *(
        ("messages", c, "SELECT")
        for c in ("id", "tenant_id", "conversation_id", "created_at")
    ),
    *(
        ("conversation_summaries", c, "SELECT")
        for c in ("id", "tenant_id", "conversation_id")
    ),
    *(("idempotency_keys", c, "SELECT") for c in ("id", "tenant_id", "expires_at")),
    *(
        ("leads", c, "SELECT")
        for c in ("id", "tenant_id", "status", "created_at", "anonymized_at")
    ),
    *(
        ("leads", c, "UPDATE")
        for c in (
            "status",
            "anonymized_at",
            "updated_at",
            "name_ciphertext",
            "email_ciphertext",
            "phone_ciphertext",
            "email_blind_index",
            "phone_blind_index",
            "key_id",
            "blind_index_key_id",
        )
    ),
    *(
        ("lead_events", c, "SELECT")
        for c in ("id", "tenant_id", "lead_id", "created_at")
    ),
    *(
        ("lead_events", c, "INSERT")
        for c in (
            "tenant_id",
            "lead_id",
            "event_type",
            "detail",
            "actor_type",
            "created_at",
        )
    ),
    *(("handoff_events", c, "SELECT") for c in ("id", "tenant_id", "conversation_id")),
}


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    settings = BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def maintenance() -> Iterator[Engine]:
    settings = MaintenanceSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_maintenance_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def owner() -> Iterator[Engine]:
    settings = OwnerSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_owner_database_url(settings))
    yield engine
    engine.dispose()


@pytest.fixture
def tenants(superuser: Engine) -> Iterator[tuple[UUID, UUID]]:
    """Do tenants, dono me 10 purani (400 din) aur 3 nayi (10 din) rows.

    Tenant hatne par unki audit rows reh jati hain (trigger superuser ko bhi
    delete nahi karne deta); har test naye tenant IDs par dekhta hai.
    """
    with superuser.begin() as conn:
        conn.execute(text("DELETE FROM tenants WHERE slug LIKE 'purge-%'"))
        ids = list(
            conn.execute(
                text(
                    "INSERT INTO tenants (slug, name) VALUES ('purge-a', 'A'), "
                    "('purge-b', 'B') RETURNING id"
                )
            ).scalars()
        )
        conn.execute(
            text("INSERT INTO tenant_settings (tenant_id) VALUES (:a), (:b)"),
            {"a": ids[0], "b": ids[1]},
        )
        for tenant in ids:
            seed(conn, tenant, 10, 400)
            seed(conn, tenant, 3, 10)
    yield ids[0], ids[1]
    with superuser.begin() as conn:
        conn.execute(text("DELETE FROM tenants WHERE slug LIKE 'purge-%'"))


def seed(conn: Any, tenant: UUID, rows: int, age_days: int) -> None:
    conn.execute(
        text(
            "INSERT INTO audit_events (tenant_id, created_at, actor_type, action, "
            "resource_type, outcome) SELECT :tenant, now() - make_interval(days => "
            ":age) - make_interval(secs => n), 'system', 'seed', 'x', 'success' "
            "FROM generate_series(1, :rows) n"
        ),
        {"tenant": tenant, "age": age_days, "rows": rows},
    )


def rows(engine: Engine, tenant: UUID) -> list[tuple[str, str, Any]]:
    """Superuser (RLS nahi lagti) se: action, outcome, detail, purani pehle."""
    with engine.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(
                    "SELECT action, outcome, detail FROM audit_events "
                    "WHERE tenant_id = :t ORDER BY created_at, id"
                ),
                {"t": tenant},
            )
        ]


def set_retention(engine: Engine, tenant: UUID, days: int) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE tenant_settings SET retention_audit_days = :d "
                "WHERE tenant_id = :t"
            ),
            {"d": days, "t": tenant},
        )


def as_maintenance(engine: Engine, tenant: UUID, *, flag: bool) -> Session:
    session = Session(engine)
    session.execute(
        text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)}
    )
    if flag:
        session.execute(text("SELECT set_config('app.audit_purge', 'on', true)"))
    return session


# --- haq aur taale ---


def test_maintenance_has_exactly_the_intended_rights(superuser: Engine) -> None:
    tables = text(
        "SELECT a.grantee::regrole::text, c.relname, a.privilege_type "
        "FROM pg_class c, aclexplode(c.relacl) a "
        "WHERE c.relnamespace = 'public'::regnamespace "
        "AND a.grantee = 'app_maintenance'::regrole"
    )
    columns = text(
        "SELECT table_name, column_name, privilege_type "
        "FROM information_schema.column_privileges "
        "WHERE grantee = 'app_maintenance' AND table_schema = 'public'"
    )
    flags = text(
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication, "
        "(SELECT count(*) FROM pg_auth_members m WHERE r.oid IN (m.member, m.roleid)), "
        "(SELECT count(*) FROM pg_shdepend s WHERE s.refobjid = r.oid "
        "AND s.deptype = 'o') "
        "FROM pg_roles r WHERE rolname = 'app_maintenance'"
    )
    with superuser.connect() as conn:
        assert {tuple(r) for r in conn.execute(tables)} == TABLE_RIGHTS
        assert {tuple(r) for r in conn.execute(columns)} == COLUMN_RIGHTS
        assert tuple(conn.execute(flags).one()) == (
            False,
            False,
            False,
            False,
            False,
            0,
            0,
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET action = 'x'",
        "TRUNCATE audit_events",
        "SELECT action FROM audit_events",
        "SELECT slug FROM tenants",
        "SELECT * FROM security_events",
        "DELETE FROM security_events",
        "SELECT * FROM users",
        "SELECT * FROM memberships",
        "INSERT INTO tenants (slug, name) VALUES ('purge-x', 'x')",
        "UPDATE tenant_settings SET retention_audit_days = 1",
    ],
)
def test_maintenance_cannot_do_anything_else(
    maintenance: Engine, tenants: tuple[UUID, UUID], statement: str
) -> None:
    with (
        as_maintenance(maintenance, tenants[0], flag=True) as session,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        session.execute(text(statement))


def test_delete_needs_the_purge_flag(
    maintenance: Engine, tenants: tuple[UUID, UUID]
) -> None:
    with (
        as_maintenance(maintenance, tenants[0], flag=False) as session,
        pytest.raises(DBAPIError, match=APPEND_ONLY),
    ):
        session.execute(text("DELETE FROM audit_events"))


def test_delete_needs_the_tenant_context(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    """Bina tenant ke RLS kuch nahi dikhati: 0 rows, kuch nahi gaya."""
    with Session(maintenance) as session:
        session.execute(text("SELECT set_config('app.audit_purge', 'on', true)"))
        assert (
            session.connection().execute(text("DELETE FROM audit_events")).rowcount == 0
        )
    assert len(rows(superuser, tenants[0])) == 13


def test_delete_spares_rows_younger_than_the_floor(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    """Setting 1 din ho tab bhi 365 se nayi row nahi jati: ek-ek row par check."""
    set_retention(superuser, tenants[0], 1)
    with (
        as_maintenance(maintenance, tenants[0], flag=True) as session,
        pytest.raises(DBAPIError, match=APPEND_ONLY),
    ):
        session.execute(text("DELETE FROM audit_events"))
    assert len(rows(superuser, tenants[0])) == 13


@pytest.mark.parametrize("role", ["owner", "superuser"])
def test_other_roles_still_cannot_delete(
    role: str, request: pytest.FixtureRequest, tenants: tuple[UUID, UUID]
) -> None:
    engine: Engine = request.getfixturevalue(role)
    with Session(engine) as session:
        session.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenants[0])}
        )
        session.execute(text("SELECT set_config('app.audit_purge', 'on', true)"))
        with pytest.raises(DBAPIError, match=APPEND_ONLY):
            session.execute(
                text(
                    "DELETE FROM audit_events "
                    "WHERE created_at < now() - interval '1 day'"
                )
            )


# --- purge ---


def test_purge_deletes_only_expired_rows_and_records_it(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    run = purge(maintenance, apply=True, batch=3)
    assert run.failed == []
    for tenant in tenants:
        got = rows(superuser, tenant)
        assert len(got) == 4  # 3 nayi + purge ka record
        assert got[:3] == [("seed", "success", {})] * 3
        action, outcome, detail = got[3]
        assert (action, outcome) == ("audit_events.purge", "success")
        assert detail["deleted"] == 10 and detail["retention_days"] == 365
        assert "cutoff" in detail
    mine = [t for t in run.tenants if t.tenant_id in tenants]
    assert [(t.expired, t.deleted) for t in mine] == [(10, 10), (10, 10)]
    # Record run id se juda hai.
    with superuser.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM audit_events WHERE request_id = :r"),
                {"r": run.run_id},
            ).scalar_one()
            == 2
        )


def test_longer_retention_keeps_more(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    set_retention(superuser, tenants[0], 500)
    run = purge(maintenance, apply=True)
    assert run.failed == []
    assert len(rows(superuser, tenants[0])) == 13  # kuch nahi gaya, record bhi nahi
    assert len(rows(superuser, tenants[1])) == 4


def test_dry_run_changes_nothing(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    run = purge(maintenance, apply=False)
    mine = [t for t in run.tenants if t.tenant_id in tenants]
    assert [(t.expired, t.deleted) for t in mine] == [(10, 0), (10, 0)]
    for tenant in tenants:
        assert len(rows(superuser, tenant)) == 13


def test_second_run_deletes_nothing_and_writes_no_record(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    purge(maintenance, apply=True)
    again = purge(maintenance, apply=True)
    assert again.deleted == 0 and again.failed == []
    assert len(rows(superuser, tenants[0])) == 4


def test_purge_record_survives_the_same_and_a_later_run(
    maintenance: Engine, tenants: tuple[UUID, UUID]
) -> None:
    """Record abhi ka hai; trigger use jaane nahi deta, flag ke saath bhi."""
    purge(maintenance, apply=True)
    with (
        as_maintenance(maintenance, tenants[0], flag=True) as session,
        pytest.raises(DBAPIError, match=APPEND_ONLY),
    ):
        session.execute(
            text(
                "DELETE FROM audit_events WHERE created_at > now() - interval '1 hour'"
            )
        )


def test_orphan_rows_are_left_alone(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    with superuser.begin() as conn:
        conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tenants[1]})
    purge(maintenance, apply=True)
    assert len(rows(superuser, tenants[1])) == 13


def test_many_batches_count_exactly(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    with superuser.begin() as conn:
        seed(conn, tenants[0], 1190, 370)  # kul 1200 purani
    run = purge(maintenance, apply=True, batch=500)
    mine = next(t for t in run.tenants if t.tenant_id == tenants[0])
    assert (mine.expired, mine.deleted) == (1200, 1200)
    got = rows(superuser, tenants[0])
    assert len(got) == 4 and got[3][2]["deleted"] == 1200


def test_deletion_and_record_are_all_or_nothing(
    maintenance: Engine,
    tenants: tuple[UUID, UUID],
    superuser: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Record likhte waqt fail ho to delete bhi wapas; failure record ban jata hai."""

    def broken(session: Session, **_kwargs: object) -> None:
        session.execute(text("SELECT no_such_function_for_test()"))

    real = purge_audit.record_audit_event
    calls = {"n": 0}

    def flaky(session: Session, **kwargs: Any) -> None:
        calls["n"] += 1
        if kwargs["outcome"] == "success" and kwargs["tenant_id"] == tenants[0]:
            broken(session)
        real(session, **kwargs)

    monkeypatch.setattr(purge_audit, "record_audit_event", flaky)
    with caplog.at_level(logging.ERROR):
        run = purge(maintenance, apply=True)
    failed = [t.tenant_id for t in run.failed]
    assert failed == [tenants[0]]
    got = rows(superuser, tenants[0])
    assert len(got) == 14  # 13 wahi ke wahi + failure record
    assert got[13][:2] == ("audit_events.purge", "failure")
    assert got[13][2] == {"deleted": 0, "error": "ProgrammingError"}
    assert len(rows(superuser, tenants[1])) == 4
    assert "audit purge failed" in caplog.text
    assert "no_such_function" not in caplog.text


def test_tenant_without_settings_is_skipped(
    maintenance: Engine, tenants: tuple[UUID, UUID], superuser: Engine
) -> None:
    with superuser.begin() as conn:
        conn.execute(
            text("DELETE FROM tenant_settings WHERE tenant_id = :t"), {"t": tenants[0]}
        )
    run = purge(maintenance, apply=True)
    assert run.failed == []
    assert len(rows(superuser, tenants[0])) == 13


def test_bad_batch_is_refused(maintenance: Engine) -> None:
    with pytest.raises(PurgeError, match="batch"):
        purge(maintenance, apply=True, batch=0)


def test_main_reports_counts_without_secrets(
    tenants: tuple[UUID, UUID],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    assert purge_audit.main([]) == 0
    out = capsys.readouterr().out
    assert "rows expired (dry run, nothing deleted)" in out
    assert os.environ["APP_MAINTENANCE_PASSWORD"] not in out
    assert purge_audit.main(["--apply", "--batch", "7"]) == 0
    assert "rows deleted" in capsys.readouterr().out


def test_unreachable_database_is_a_clear_error_without_details() -> None:
    dead = create_engine("postgresql+psycopg://app_maintenance:x@127.0.0.1:1/none")
    with pytest.raises(PurgeError, match=r"cannot list tenants: OperationalError$"):
        purge(dead, apply=True)


def test_failure_that_cannot_be_recorded_is_only_logged(
    maintenance: Engine,
    tenants: tuple[UUID, UUID],
    superuser: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def always_broken(session: Session, **_kwargs: object) -> None:
        session.execute(text("SELECT no_such_function_for_test()"))

    monkeypatch.setattr(purge_audit, "record_audit_event", always_broken)
    with caplog.at_level(logging.ERROR):
        run = purge(maintenance, apply=True)
    assert {t.tenant_id for t in run.failed} == set(tenants)
    assert "audit purge failure not recorded: ProgrammingError" in caplog.text
    assert "no_such_function" not in caplog.text
    for tenant in tenants:
        assert len(rows(superuser, tenant)) == 13  # kuch nahi gaya, kuch nahi bana


def test_main_exits_1_when_a_tenant_fails(
    tenants: tuple[UUID, UUID],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def always_broken(session: Session, **_kwargs: object) -> None:
        session.execute(text("SELECT no_such_function_for_test()"))

    monkeypatch.setattr(purge_audit, "record_audit_event", always_broken)
    assert purge_audit.main(["--apply"]) == 1
    assert "audit purge failed for" in capsys.readouterr().err
