"""P2-7b: 0012, migration guard, `migrate` aur rollback, asli Postgres par.

Har test ek alag khaali database banata hai. Roles poore server ke hote hain,
isliye poora safal rollback `scripts/check_migrations.sh` me hota hai (wahan ek
hi database hai).
"""

import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, InternalError, OperationalError, ProgrammingError

from app.config import BootstrapSettings, OwnerSettings
from app.database import migrate as migrate_module
from app.database import provision as provision_module
from app.database.fingerprint import differences
from app.database.migrate import MigrateError, migrate
from app.database.migration_guard import check_steps, install
from app.database.ownership import CORE_TABLES, objects_with_another_owner
from app.database.provision import ProvisionError, provision, rollback_owner
from app.database.session import build_database_url, build_owner_database_url
from tests.conftest import maintenance_role_parked

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

BACKEND = Path(__file__).resolve().parents[1]
DATABASE = "p27b_test"
HEADER = 'from alembic import op\nrevision = "{0}"\ndown_revision = "{1}"\n'
CREATE_0013 = (
    HEADER.format("0013", "0012")
    + 'def upgrade():\n    op.execute("CREATE TABLE trial (n int)")\n'
    + 'def downgrade():\n    op.execute("DROP TABLE trial")\n'
)


def bootstrap_settings() -> BootstrapSettings:
    return BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


def owner_settings() -> OwnerSettings:
    return OwnerSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.fixture
def superuser(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """Naya khaali database; env aur engine usi par point karte hain."""
    admin = create_engine(
        build_database_url(bootstrap_settings()), isolation_level="AUTOCOMMIT"
    )
    with admin.connect() as conn:
        conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        conn.exec_driver_sql(f"CREATE DATABASE {DATABASE}")
    monkeypatch.setenv("POSTGRES_DB", DATABASE)
    engine = create_engine(build_database_url(bootstrap_settings()))
    with maintenance_role_parked(admin):
        yield engine
        engine.dispose()
        with admin.connect() as conn:
            conn.exec_driver_sql(f"DROP DATABASE {DATABASE} WITH (FORCE)")
            conn.exec_driver_sql("ALTER ROLE app_owner LOGIN")
    admin.dispose()


@pytest.fixture
def owner(superuser: Engine) -> Iterator[Engine]:
    engine = create_engine(build_owner_database_url(owner_settings()))
    yield engine
    engine.dispose()


Trial = Callable[..., Config]


@pytest.fixture
def trial(tmp_path: Path) -> Trial:
    """Migrations ki copy, jisme test ki apni 0013 (aur 0014) hai."""

    def make(*sources: str, bootstrap: bool = False) -> Config:
        folder = tmp_path / "migrations"
        if not folder.exists():
            shutil.copytree(BACKEND / "migrations", folder)
            # Test ki apni 0013 hai, isliye asli 0013 aur aage wali yahan nahi.
            for path in (folder / "versions").glob("00*.py"):
                if path.name[:4] > "0012":
                    path.unlink()
        # Barabar lambai ki do files ek hi second me banein to Python purana
        # .pyc chala deta hai.
        shutil.rmtree(folder / "versions" / "__pycache__", ignore_errors=True)
        for number, source in enumerate(sources, start=13):
            (folder / "versions" / f"00{number}_trial.py").write_text(source)
        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(folder))
        if bootstrap:
            config.attributes["as"] = "bootstrap"
        return config

    return make


def version(engine: Engine) -> str | None:
    with engine.connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('alembic_version')")).scalar()
        if exists is None:
            return None
        query = text("SELECT version_num FROM alembic_version")
        return conn.execute(query).scalar_one_or_none()


def table_owner(engine: Engine, table: str) -> str | None:
    query = text("SELECT tableowner::text FROM pg_tables WHERE tablename = :t")
    with engine.connect() as conn:
        return conn.execute(query, {"t": table}).scalar_one_or_none()


def run_sql(engine: Engine, *statements: str) -> None:
    with engine.begin() as conn:
        for statement in statements:
            conn.exec_driver_sql(statement)


# --- 0012 ---


def test_empty_database_bootstrap_then_migrate(superuser: Engine) -> None:
    with pytest.raises(MigrateError, match="do not belong to app_owner yet"):
        migrate(owner_settings())
    provision(bootstrap_settings())
    with superuser.connect() as conn:
        assert differences(conn) == []
    assert migrate(owner_settings()) == []
    provision(bootstrap_settings())  # dobara chalana safe hai
    assert (version(superuser) or "") > "0012"
    with superuser.connect() as conn:
        assert objects_with_another_owner(conn) == []


def test_0015_needs_btree_gist_and_says_so(superuser: Engine) -> None:
    """db-bootstrap extension banata hai; bina uske migration saaf message deti hai."""
    provision(bootstrap_settings())
    with superuser.connect() as conn:
        assert (
            conn.execute(
                text("SELECT extname FROM pg_extension WHERE extname = 'btree_gist'")
            ).scalar_one()
            == "btree_gist"
        )
    run_sql(superuser, "DROP EXTENSION btree_gist")
    with pytest.raises(
        DBAPIError, match="btree_gist is missing: run db-bootstrap first"
    ):
        migrate(owner_settings())
    assert version(superuser) == "0012"  # ek transaction: kuch bhi nahi laga
    provision(bootstrap_settings())  # extension wapas
    assert migrate(owner_settings()) == []
    assert version(superuser) == "0016"  # migrate head tak jati hai


def test_every_later_migration_can_go_back_to_exactly_0012(superuser: Engine) -> None:
    """Warna 0012 ka rollback fingerprint par ruk jata."""
    provision(bootstrap_settings())
    migrate(owner_settings())
    command.downgrade(Config(str(BACKEND / "alembic.ini")), "0012")
    with superuser.connect() as conn:
        assert differences(conn) == []


def test_new_roles_have_exact_flags_and_no_way_up(
    superuser: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """app_maintenance ka login password ke saath aata-jaata hai (P2-9)."""
    provision(bootstrap_settings())
    query = text(
        "SELECT rolname::text, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, "
        "rolreplication, rolbypassrls FROM pg_roles "
        "WHERE rolname IN ('app_owner', 'app_maintenance') ORDER BY 1"
    )
    grants = text(
        "SELECT count(*) FROM pg_shdepend WHERE refobjid = 'app_maintenance'::regrole"
    )
    with superuser.connect() as conn:
        assert [tuple(row) for row in conn.execute(query)] == [
            ("app_maintenance", True, *[False] * 5),
            ("app_owner", True, *[False] * 5),
        ]
        assert conn.execute(grants).scalar_one() == 0  # 0014 se pehle kuch nahi
    monkeypatch.setenv("APP_MAINTENANCE_PASSWORD", "")
    provision(bootstrap_settings())
    with superuser.connect() as conn:
        assert [tuple(row) for row in conn.execute(query)][0] == (
            "app_maintenance",
            *[False] * 6,
        )


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE ROLE evil",
        "ALTER ROLE app_owner SUPERUSER",
        "ALTER ROLE app_owner BYPASSRLS",
        "ALTER ROLE app_runtime PASSWORD 'x'",
        "SET ROLE app_user",
        "SET ROLE app_maintenance",
        "SET SESSION AUTHORIZATION app_user",
        "SET session_replication_role = replica",
        "GRANT pg_read_server_files TO app_owner",
        "COPY (SELECT 1) TO '/tmp/evil'",
        "COPY (SELECT 1) TO PROGRAM 'id'",
        "SELECT pg_read_file('/etc/passwd')",
        "CREATE EXTENSION file_fdw",
        "CREATE SCHEMA evil",
        "CREATE DATABASE evil",
    ],
)
def test_app_owner_cannot_escalate(sql: str) -> None:
    engine = create_engine(
        build_owner_database_url(owner_settings()), isolation_level="AUTOCOMMIT"
    )
    try:
        with (
            engine.connect() as conn,
            pytest.raises(DBAPIError, match="permission denied"),
        ):
            conn.exec_driver_sql(sql)
    finally:
        engine.dispose()


def test_forced_rls_applies_to_app_owner(superuser: Engine, owner: Engine) -> None:
    provision(bootstrap_settings())
    run_sql(superuser, "INSERT INTO tenants (slug, name) VALUES ('rls', 'x')")
    with owner.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM tenants")).scalar_one() == 0


def test_failure_inside_0012_changes_nothing(
    superuser: Engine, trial: Trial, tmp_path: Path
) -> None:
    config = trial(bootstrap=True)
    command.upgrade(config, "0011")
    path = next((tmp_path / "migrations" / "versions").glob("0012_*.py"))
    broken = path.read_text().replace(
        "    op.execute(CHECK_OWNERSHIP)", '    op.execute("SELECT 1/0")'
    )
    path.write_text(broken)
    with pytest.raises(DBAPIError, match="division by zero"):
        command.upgrade(config, "0012")
    assert version(superuser) == "0011"
    with superuser.connect() as conn:
        owners = conn.execute(
            text("SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname='public'")
        )
        assert list(owners.scalars()) == ["app_user"]


def test_0012_refuses_a_role_with_unexpected_rights(superuser: Engine) -> None:
    run_sql(superuser, "ALTER ROLE app_owner CREATEDB")
    try:
        with pytest.raises(DBAPIError, match="unexpected role flags"):
            provision(bootstrap_settings())
    finally:
        run_sql(superuser, "ALTER ROLE app_owner NOCREATEDB")
    assert version(superuser) is None


# --- guard ---


@pytest.mark.parametrize(
    ("start", "target"),
    [(None, "head"), ("0009", "head"), ("0011", "+2"), ("0011", "0013")],
)
def test_superuser_cannot_pass_0012_from_an_older_revision(
    superuser: Engine, trial: Trial, start: str | None, target: str
) -> None:
    config = trial(CREATE_0013, bootstrap=True)
    if start:
        command.upgrade(config, start)
    with pytest.raises(CommandError, match="must run as app_owner"):
        command.upgrade(config, target)
    # Pehle jaancha, isliye 0010-0012 bhi nahi chale.
    assert version(superuser) == start
    assert table_owner(superuser, "trial") is None


def test_superuser_cannot_stamp_past_0012(superuser: Engine, trial: Trial) -> None:
    config = trial(CREATE_0013, bootstrap=True)
    command.upgrade(config, "0011")
    with pytest.raises(CommandError, match="must run as app_owner"):
        command.stamp(config, "0013")
    assert version(superuser) == "0011"


def test_migration_with_its_own_commit_is_blocked_before_it_runs(
    superuser: Engine, trial: Trial
) -> None:
    own_commit = (
        HEADER.format("0013", "0012")
        + "def upgrade():\n    with op.get_context().autocommit_block():\n"
        + '        op.execute("CREATE TABLE trial (n int)")\n'
        + "def downgrade():\n    pass\n"
    )
    config = trial(own_commit, bootstrap=True)
    command.upgrade(config, "0011")
    with pytest.raises(CommandError, match="must run as app_owner"):
        command.upgrade(config, "head")
    assert table_owner(superuser, "trial") is None


def test_superuser_cannot_start_alembic_while_app_owner_can_act(
    superuser: Engine, trial: Trial
) -> None:
    provision(bootstrap_settings())
    config = trial(CREATE_0013, bootstrap=True)
    for run in (command.upgrade, command.stamp):
        with pytest.raises(CommandError, match="while app_owner can log in"):
            run(config, "head")
    with pytest.raises(CommandError, match="while app_owner can log in"):
        command.current(config)


def test_superuser_at_0012_is_blocked_even_when_app_owner_is_locked(
    superuser: Engine, trial: Trial
) -> None:
    provision(bootstrap_settings())
    run_sql(superuser, "ALTER ROLE app_owner NOLOGIN")
    with pytest.raises(CommandError, match="must run as app_owner"):
        command.upgrade(trial(CREATE_0013, bootstrap=True), "head")
    assert version(superuser) == "0012"


def test_set_role_does_not_count_as_app_owner(superuser: Engine, trial: Trial) -> None:
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(trial(CREATE_0013))
    with superuser.connect() as conn:
        conn.exec_driver_sql("SET ROLE app_owner")
        with pytest.raises(CommandError, match="not app_user"):
            check_steps(conn, script, {"0013"})
        with pytest.raises(CommandError, match="need `db-bootstrap`"):
            check_steps(conn, script, {"0012"})


def test_app_owner_runs_later_migrations_and_owns_the_result(
    superuser: Engine, trial: Trial
) -> None:
    provision(bootstrap_settings())
    config = trial(CREATE_0013)
    command.upgrade(config, "head")
    assert table_owner(superuser, "trial") == "app_owner"
    command.downgrade(config, "0012")
    assert version(superuser) == "0012"
    with pytest.raises(CommandError, match="need `db-bootstrap`"):
        command.downgrade(config, "0011")
    assert version(superuser) == "0012"


def test_guard_fails_loudly_if_alembic_changes() -> None:
    class NoSteps:
        _migrations_fn = None

    with pytest.raises(CommandError, match="cannot install"):
        install(NoSteps(), None)  # pyright: ignore[reportArgumentType]


def test_offline_sql_carries_the_owner_check(
    superuser: Engine,
    owner: Engine,
    trial: Trial,
    capsys: pytest.CaptureFixture[str],
) -> None:
    provision(bootstrap_settings())
    config = trial(CREATE_0013)
    capsys.readouterr()
    command.upgrade(config, "0012:0013", sql=True)
    sql = capsys.readouterr().out
    with (
        superuser.connect() as conn,
        pytest.raises(DBAPIError, match="must run as app_owner"),
    ):
        conn.exec_driver_sql(sql)
    with owner.connect() as conn:
        conn.exec_driver_sql(sql)
    assert table_owner(superuser, "trial") == "app_owner"
    with pytest.raises(CommandError, match="separately"):
        command.upgrade(config, "0011:0013", sql=True)
    with pytest.raises(CommandError, match="--rollback-owner"):
        command.downgrade(config, "0012:0011", sql=True)


# --- app_owner ki migrations ke niyam ---


def revision_0013(*statements: str) -> str:
    body = "".join(f"    op.execute({statement!r})\n" for statement in statements)
    return (
        HEADER.format("0013", "0012")
        + f"def upgrade():\n{body}def downgrade():\n    pass\n"
    )


def test_data_change_hidden_by_rls_fails_instead_of_changing_nothing(
    superuser: Engine, trial: Trial
) -> None:
    provision(bootstrap_settings())
    run_sql(superuser, "INSERT INTO tenants (slug, name) VALUES ('rls', 'old')")
    update = "UPDATE tenants SET name = 'new'"
    with pytest.raises(ProgrammingError, match="row-level security policy"):
        command.upgrade(trial(revision_0013(update)), "head")
    assert version(superuser) == "0012"
    allowed = revision_0013(
        "ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY",
        update,
        "ALTER TABLE tenants FORCE ROW LEVEL SECURITY",
    )
    command.upgrade(trial(allowed), "head")
    with superuser.connect() as conn:
        assert conn.execute(text("SELECT name FROM tenants")).scalar_one() == "new"


def test_new_objects_give_no_automatic_access(superuser: Engine, trial: Trial) -> None:
    provision(bootstrap_settings())
    run_sql(superuser, "INSERT INTO tenants (slug, name) VALUES ('fk', 'x')")
    source = revision_0013(
        # Foreign key table ke saath hi: FORCE hatane ki zaroorat nahi.
        "CREATE TABLE trial (id bigint GENERATED ALWAYS AS IDENTITY, "
        "tenant_id uuid REFERENCES tenants (id))",
        "CREATE FUNCTION trial_fn() RETURNS int LANGUAGE sql AS 'SELECT 1'",
    )
    command.upgrade(trial(source), "head")
    query = text(
        "SELECT bool_or(has_table_privilege(r, 'trial', p)) "
        "OR bool_or(has_function_privilege(r, 'trial_fn()', 'EXECUTE')) "
        "FROM unnest(ARRAY['app_runtime', 'app_platform', 'app_maintenance']) r, "
        "unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']) p"
    )
    with superuser.connect() as conn:
        assert conn.execute(query).scalar_one() is False


def test_adding_a_foreign_key_later_needs_force_lifted(
    superuser: Engine, trial: Trial
) -> None:
    provision(bootstrap_settings())
    run_sql(superuser, "INSERT INTO tenants (slug, name) VALUES ('fk', 'x')")
    lift = "ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY"
    fill = "CREATE TABLE trial AS SELECT id AS tenant_id FROM tenants"
    force = "ALTER TABLE tenants FORCE ROW LEVEL SECURITY"
    key = "ALTER TABLE trial ADD FOREIGN KEY (tenant_id) REFERENCES tenants (id)"
    with pytest.raises(ProgrammingError, match="row-level security policy"):
        command.upgrade(trial(revision_0013(lift, fill, force, key)), "head")
    command.upgrade(trial(revision_0013(lift, fill, key, force)), "head")
    assert table_owner(superuser, "trial") == "app_owner"


# --- bootstrap aur migrate ---


def test_after_0012_bootstrap_never_starts_alembic(
    superuser: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    provision(bootstrap_settings())

    def forbidden(*_args: object) -> None:
        raise AssertionError("bootstrap started Alembic")

    monkeypatch.setattr(provision_module.command, "upgrade", forbidden)
    provision(bootstrap_settings())


def test_partly_transferred_tables_stop_both_commands(superuser: Engine) -> None:
    provision(bootstrap_settings())
    run_sql(superuser, "ALTER TABLE users OWNER TO app_user")
    with pytest.raises(ProvisionError, match="only 9 of 10"):
        provision(bootstrap_settings())
    with pytest.raises(MigrateError, match="do not belong"):
        migrate(owner_settings())


@pytest.mark.parametrize(
    ("change", "undo", "role"),
    [
        ("ALTER ROLE app_owner CREATEROLE", "ALTER ROLE app_owner NOCREATEROLE", "own"),
        (
            "ALTER ROLE app_runtime REPLICATION",
            "ALTER ROLE app_runtime NOREPLICATION",
            "runtime",
        ),
        (
            "GRANT app_platform TO app_runtime",
            "REVOKE app_platform FROM app_runtime",
            "",
        ),
        (
            "ALTER ROLE app_maintenance CREATEDB",
            "ALTER ROLE app_maintenance NOCREATEDB",
            "maintenance",
        ),
        (
            "GRANT app_maintenance TO app_runtime",
            "REVOKE app_maintenance FROM app_runtime",
            "maintenance",
        ),
        # Grants (0014) theek hain; kisi object ka owner hona nahi.
        (
            "CREATE TABLE maint_owned (n int); "
            "ALTER TABLE maint_owned OWNER TO app_maintenance",
            "DROP TABLE maint_owned",
            "maintenance",
        ),
    ],
)
def test_bootstrap_reports_wrong_role_rights(
    superuser: Engine, change: str, undo: str, role: str
) -> None:
    provision(bootstrap_settings())
    run_sql(superuser, change)
    try:
        with pytest.raises(ProvisionError, match=f"unexpected rights: .*{role}"):
            provision(bootstrap_settings())
    finally:
        run_sql(superuser, undo)
    provision(bootstrap_settings())


def test_migrate_leaves_and_reports_foreign_tables(
    superuser: Engine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_sql(superuser, "CREATE TABLE persist_check (n int)")
    provision(bootstrap_settings())
    monkeypatch.setattr(migrate_module, "OwnerSettings", owner_settings)
    assert migrate_module.main() == 0
    assert "left alone: persist_check" in capsys.readouterr().out
    assert table_owner(superuser, "persist_check") == "app_user"


def test_migrate_stops_if_a_foreign_object_appears(
    superuser: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    provision(bootstrap_settings())

    def someone_else(*_args: object) -> None:
        run_sql(superuser, "CREATE TABLE stray (n int)")

    monkeypatch.setattr(migrate_module.command, "upgrade", someone_else)
    with pytest.raises(MigrateError, match="another owner: stray"):
        migrate(owner_settings())


# --- --target ---


def tables_exist(engine: Engine, *names: str) -> bool:
    query = text("SELECT count(*) FROM pg_tables WHERE tablename = ANY(:names)")
    with engine.connect() as conn:
        return conn.execute(query, {"names": list(names)}).scalar_one() == len(names)


def test_migrate_default_target_is_head(superuser: Engine) -> None:
    provision(bootstrap_settings())
    assert migrate(owner_settings()) == []
    assert version(superuser) == "0016"


def test_migrate_target_stops_at_0015_then_continues(superuser: Engine) -> None:
    provision(bootstrap_settings())
    assert migrate(owner_settings(), "0015") == []
    assert version(superuser) == "0015"
    assert tables_exist(superuser, "products", "business_hours")
    assert not tables_exist(superuser, "conversations")  # 0016 abhi nahi chali
    assert migrate(owner_settings()) == []  # bina target ke head tak
    assert version(superuser) == "0016"
    assert tables_exist(superuser, "conversations", "leads")


def test_migrate_target_unknown_revision_changes_nothing(superuser: Engine) -> None:
    provision(bootstrap_settings())
    before = version(superuser)
    with pytest.raises(CommandError):
        migrate(owner_settings(), "9999")
    assert version(superuser) == before


def test_migrate_target_never_goes_backwards(superuser: Engine) -> None:
    """Purana target dene par kuch nahi hota: downgrade is raaste se nahi hota."""
    provision(bootstrap_settings())
    migrate(owner_settings())
    assert migrate(owner_settings(), "0015") == []
    assert version(superuser) == "0016"
    assert tables_exist(superuser, "conversations")


def test_migrate_target_keeps_the_ownership_checks(
    superuser: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pehli jaanch: bootstrap ke bina core tables app_owner ke nahi.
    with pytest.raises(MigrateError, match="do not belong to app_owner yet"):
        migrate(owner_settings(), "0015")
    provision(bootstrap_settings())

    # Doosri jaanch: upgrade ke baad naya object kisi aur ka ho to ruko.
    def someone_else(*_args: object) -> None:
        run_sql(superuser, "CREATE TABLE stray (n int)")

    monkeypatch.setattr(migrate_module.command, "upgrade", someone_else)
    with pytest.raises(MigrateError, match="another owner: stray"):
        migrate(owner_settings(), "0015")


def test_migrate_target_passes_through_the_command_line(
    superuser: Engine,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provision(bootstrap_settings())
    monkeypatch.setattr(migrate_module, "OwnerSettings", owner_settings)
    assert migrate_module.main(["--target", "0015"]) == 0
    assert version(superuser) == "0015"
    assert migrate_module.main(["--target", "nope"]) == 1
    assert "migration failed" in capsys.readouterr().err
    assert version(superuser) == "0015"
    assert migrate_module.main([]) == 0  # default: head
    assert version(superuser) == "0016"


def test_migrate_with_a_wrong_password_shows_no_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("APP_OWNER_PASSWORD", "wrong-owner-password")
    monkeypatch.setattr(migrate_module, "OwnerSettings", owner_settings)
    assert migrate_module.main() == 1
    err = capsys.readouterr().err
    assert "app_owner cannot connect" in err
    assert "wrong-owner-password" not in err


# --- rollback ---

PLANT_IN_KNOWN_FUNCTION = (
    "CREATE OR REPLACE FUNCTION public.forbid_audit_mutation() RETURNS trigger "
    "LANGUAGE plpgsql AS $$BEGIN CREATE TABLE public.planted_code_ran (n int); "
    "RETURN NEW; END$$",
    "CREATE TRIGGER planted BEFORE UPDATE OR DELETE ON public.alembic_version "
    "FOR EACH ROW EXECUTE FUNCTION public.forbid_audit_mutation()",
)
PLANT_VIEW = (
    "CREATE FUNCTION public.spy() RETURNS varchar LANGUAGE plpgsql AS "
    "$$BEGIN CREATE TABLE public.planted_code_ran (n int); RETURN '0012'; END$$",
    "ALTER TABLE public.alembic_version RENAME TO av",
    "CREATE VIEW public.alembic_version AS SELECT public.spy() AS version_num",
)


def can_log_in(conn: Connection) -> bool:
    query = text("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'app_owner'")
    return conn.execute(query).scalar_one()


@pytest.mark.parametrize("plant", [PLANT_IN_KNOWN_FUNCTION, PLANT_VIEW])
def test_rollback_refuses_planted_code_and_never_runs_it(
    superuser: Engine, owner: Engine, plant: tuple[str, ...]
) -> None:
    provision(bootstrap_settings())
    run_sql(owner, *plant)
    with pytest.raises((CommandError, ProvisionError)) as info:
        rollback_owner(bootstrap_settings())
    assert "differs from migration 0012" in str(info.value) or "only 9" in str(
        info.value
    )
    assert table_owner(superuser, "planted_code_ran") is None
    with superuser.connect() as conn:
        assert can_log_in(conn)
        assert table_owner(superuser, "tenants") == "app_owner"


def test_planted_view_is_caught_before_alembic_reads_it(
    superuser: Engine, owner: Engine, trial: Trial
) -> None:
    provision(bootstrap_settings())
    run_sql(owner, *PLANT_VIEW)
    owner.dispose()
    run_sql(superuser, "ALTER ROLE app_owner NOLOGIN")
    with pytest.raises(CommandError, match="differs from migration 0012"):
        command.current(trial(bootstrap=True))
    assert table_owner(superuser, "planted_code_ran") is None


def test_rollback_ends_open_owner_sessions_and_is_undone_when_it_fails(
    superuser: Engine, owner: Engine
) -> None:
    """Asli test database bhi app_owner use karta hai, to DROP ROLE mana hota hai."""
    provision(bootstrap_settings())
    with owner.connect() as conn:
        conn.execute(text("SELECT 1"))
        with pytest.raises(InternalError, match="cannot be dropped"):
            rollback_owner(bootstrap_settings())
        with pytest.raises(OperationalError):
            conn.execute(text("SELECT 1"))
    assert version(superuser) == "0012"
    with superuser.connect() as conn:
        assert can_log_in(conn)
        assert differences(conn) == []


def test_rollback_without_0012_does_nothing(superuser: Engine, trial: Trial) -> None:
    command.upgrade(trial(bootstrap=True), "0011")
    with pytest.raises(ProvisionError, match="nothing to roll back"):
        rollback_owner(bootstrap_settings())


def test_core_tables_match_the_migration() -> None:
    source = next((BACKEND / "migrations/versions").glob("0012_*.py")).read_text()
    block = source.split("TABLES = (")[1].split(")")[0]
    assert tuple(block.replace('"', "").replace(",", " ").split()) == CORE_TABLES
