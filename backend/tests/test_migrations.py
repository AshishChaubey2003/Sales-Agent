from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def alembic_config(monkeypatch: pytest.MonkeyPatch) -> Config:
    # Offline mode (--sql) database se connect nahi karta, par URL banane ke
    # liye Settings ko password chahiye. Isliye test ka nakli password.
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    return config


def test_there_is_exactly_one_migration_head(alembic_config: Config) -> None:
    script = ScriptDirectory.from_config(alembic_config)
    assert len(script.get_heads()) == 1


def test_upgrade_sql_creates_tenants_table(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0012", sql=True)
    sql = capsys.readouterr().out
    assert "CREATE TABLE tenants" in sql
    assert "tenants_slug_key" in sql
    assert "tenants_status_check" in sql


def test_downgrade_sql_drops_tenants_table(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.downgrade(alembic_config, "0001:base", sql=True)
    sql = capsys.readouterr().out
    assert "DROP TABLE tenants" in sql


def test_runtime_role_cannot_bypass_security(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0001:0002", sql=True)
    sql = capsys.readouterr().out
    assert "CREATE ROLE app_runtime" in sql
    assert "NOSUPERUSER" in sql
    assert "NOBYPASSRLS" in sql
    assert "GRANT SELECT ON tenants TO app_runtime" in sql


def test_runtime_role_migration_has_no_password(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0001:0002", sql=True)
    sql = capsys.readouterr().out
    assert "PASSWORD" not in sql.upper()


def test_downgrade_drops_runtime_role(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.downgrade(alembic_config, "0002:0001", sql=True)
    sql = capsys.readouterr().out
    assert "DROP ROLE app_runtime" in sql


def test_tenant_settings_has_row_level_security(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0002:0003", sql=True)
    sql = capsys.readouterr().out
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "CREATE POLICY tenant_isolation ON tenant_settings" in sql
    assert "current_setting('app.tenant_id', true)" in sql
    assert "GRANT SELECT, INSERT, UPDATE ON tenant_settings" in sql


def test_runtime_can_insert_tenants_but_not_delete(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0003:0004", sql=True)
    sql = capsys.readouterr().out
    assert "GRANT INSERT ON tenants TO app_runtime" in sql
    assert "DELETE" not in sql


def test_audit_events_is_append_only_and_tenant_isolated(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0004:0005", sql=True)
    sql = capsys.readouterr().out
    assert "CREATE TABLE audit_events" in sql
    assert "GENERATED ALWAYS AS IDENTITY" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "CREATE POLICY tenant_isolation ON audit_events" in sql
    assert "BEFORE UPDATE OR DELETE ON audit_events" in sql
    assert "BEFORE TRUNCATE ON audit_events" in sql


def test_runtime_gets_insert_only_on_audit_events(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0004:0005", sql=True)
    sql = capsys.readouterr().out
    assert "GRANT INSERT ON audit_events TO app_runtime" in sql
    for forbidden in ("GRANT SELECT", "GRANT UPDATE", "GRANT DELETE", "GRANT ALL"):
        assert forbidden not in sql


def test_tenants_table_gets_row_level_security(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0005:0006", sql=True)
    sql = capsys.readouterr().out
    assert "ALTER TABLE tenants ENABLE ROW LEVEL SECURITY" in sql
    assert "ALTER TABLE tenants FORCE ROW LEVEL SECURITY" in sql
    assert "CREATE POLICY tenant_isolation ON tenants FOR SELECT" in sql
    assert "CREATE POLICY platform_admin_access ON tenants FOR ALL" in sql
    assert "app.platform_admin" in sql
    assert "GRANT" not in sql


def test_identity_tables_have_forced_rls_and_read_only_grants(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0006:0007", sql=True)
    sql = capsys.readouterr().out
    for table in ("roles", "memberships", "role_permissions"):
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in sql
        assert f"CREATE POLICY tenant_isolation ON {table}" in sql
    grants = [line for line in sql.splitlines() if line.startswith("GRANT")]
    assert grants
    assert all(line.startswith("GRANT SELECT ON ") for line in grants)
    assert not any(" users " in line for line in grants)


def test_system_roles_are_read_only_for_the_runtime_role(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0007:0008", sql=True)
    sql = capsys.readouterr().out
    for table in ("roles", "role_permissions"):
        policy = f"CREATE POLICY system_roles_read ON {table} FOR SELECT TO app_runtime"
        assert policy in sql
    grants = [line for line in sql.splitlines() if line.startswith("GRANT")]
    assert grants == ["GRANT SELECT (id, issuer, subject) ON users TO app_runtime;"]


def test_platform_role_migration_has_no_password_and_no_broad_grants(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0009:0010", sql=True)
    sql = capsys.readouterr().out
    assert "PASSWORD" not in sql
    assert "GRANT ALL" not in sql
    assert "DROP POLICY platform_admin_access ON tenants" in sql
    assert "REVOKE INSERT ON tenants FROM app_runtime" in sql


def test_owner_migration_never_uses_bulk_ownership_commands(
    alembic_config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(alembic_config, "0011:0012", sql=True)
    sql = capsys.readouterr().out
    assert sql.count(" OWNER TO app_owner;") == 14
    for forbidden in ("REASSIGN", "DROP OWNED", "GRANT ALL", "PASSWORD"):
        assert forbidden not in sql
