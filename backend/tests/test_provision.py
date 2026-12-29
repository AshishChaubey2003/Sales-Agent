from types import SimpleNamespace
from typing import Any

import pytest
from psycopg import sql

from app.config import BootstrapSettings
from app.database.provision import (
    ProvisionError,
    check_credentials,
    check_maintenance_password,
    check_owner_password,
    check_platform_password,
    main,
    set_passwords,
    validate_role_flags,
)


def make_settings() -> BootstrapSettings:
    return BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_runtime_password_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.delenv("APP_RUNTIME_PASSWORD", raising=False)
    with pytest.raises(ProvisionError, match="APP_RUNTIME_PASSWORD is required"):
        check_credentials(make_settings())


def test_empty_runtime_password_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "")
    with pytest.raises(ProvisionError):
        check_credentials(make_settings())


def test_runtime_password_must_differ_from_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "same-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "same-secret")
    with pytest.raises(ProvisionError, match="must differ") as info:
        check_credentials(make_settings())
    assert "same-secret" not in str(info.value)


def test_valid_credentials_return_runtime_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    assert check_credentials(make_settings()) == "runtime-secret"


@pytest.mark.parametrize(
    ("platform", "expected"), [("", None), ("platform-secret", "platform-secret")]
)
def test_platform_password_is_optional(
    monkeypatch: pytest.MonkeyPatch, platform: str, expected: str | None
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    monkeypatch.setenv("APP_PLATFORM_PASSWORD", platform)
    assert check_platform_password(make_settings()) == expected


@pytest.mark.parametrize("value", [None, ""])
def test_schema_owner_password_is_required(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.delenv("APP_OWNER_PASSWORD", raising=False)
    if value is not None:
        monkeypatch.setenv("APP_OWNER_PASSWORD", value)
    with pytest.raises(ProvisionError, match="APP_OWNER_PASSWORD is required"):
        check_owner_password(make_settings())


@pytest.mark.parametrize(
    "reused", ["owner-secret", "runtime-secret", "platform-secret"]
)
def test_schema_owner_password_must_differ_from_the_others(
    monkeypatch: pytest.MonkeyPatch, reused: str
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    monkeypatch.setenv("APP_PLATFORM_PASSWORD", "platform-secret")
    monkeypatch.setenv("APP_OWNER_PASSWORD", reused)
    with pytest.raises(ProvisionError, match="must differ") as info:
        check_owner_password(make_settings())
    assert reused not in str(info.value)


@pytest.mark.parametrize("reused", ["owner-secret", "runtime-secret"])
def test_platform_password_must_differ_from_the_others(
    monkeypatch: pytest.MonkeyPatch, reused: str
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    monkeypatch.setenv("APP_PLATFORM_PASSWORD", reused)
    with pytest.raises(ProvisionError, match="must differ") as info:
        check_platform_password(make_settings())
    assert reused not in str(info.value)


def test_main_fails_safely_without_owner_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    monkeypatch.chdir("/")  # asli .env yahan nahi milti
    monkeypatch.setattr("app.database.provision.BootstrapSettings", _no_env_file)
    assert main() == 2
    err = capsys.readouterr().err
    assert "POSTGRES_PASSWORD" in err
    assert "runtime-secret" not in err


def test_main_fails_safely_without_runtime_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.delenv("APP_RUNTIME_PASSWORD", raising=False)
    monkeypatch.setattr("app.database.provision.BootstrapSettings", _no_env_file)
    assert main() == 1
    err = capsys.readouterr().err
    assert "APP_RUNTIME_PASSWORD is required" in err
    assert "owner-secret" not in err


def _no_env_file() -> BootstrapSettings:
    return BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


class FakeRow:
    def __init__(self, rolsuper: bool, rolbypassrls: bool, rolcanlogin: bool) -> None:
        self.rolsuper = rolsuper
        self.rolbypassrls = rolbypassrls
        self.rolcanlogin = rolcanlogin


def test_role_flags_accept_a_restricted_login_role() -> None:
    validate_role_flags(FakeRow(False, False, True))  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (None, "does not exist"),
        (FakeRow(True, False, True), "NOSUPERUSER and NOBYPASSRLS"),
        (FakeRow(False, True, True), "NOSUPERUSER and NOBYPASSRLS"),
        (FakeRow(False, False, False), "cannot log in"),
    ],
)
def test_role_flags_reject_unsafe_roles(flags: object, message: str) -> None:
    with pytest.raises(ProvisionError, match=message):
        validate_role_flags(flags)  # pyright: ignore[reportArgumentType]


def test_main_reports_success(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setattr("app.database.provision.BootstrapSettings", _no_env_file)
    monkeypatch.setenv("APP_PLATFORM_PASSWORD", "")
    monkeypatch.setattr("app.database.provision.provision", lambda _settings: None)
    assert main() == 0
    out = capsys.readouterr().out
    assert "runtime role configured" in out
    assert "platform role login is disabled" in out


def test_main_reports_provision_failure_without_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setattr("app.database.provision.BootstrapSettings", _no_env_file)

    def boom(_settings: BootstrapSettings) -> None:
        raise ProvisionError("runtime role must be NOSUPERUSER and NOBYPASSRLS")

    monkeypatch.setattr("app.database.provision.provision", boom)
    assert main() == 1
    err = capsys.readouterr().err
    assert "NOSUPERUSER" in err
    assert "owner-secret" not in err


def test_rollback_flag_runs_only_the_rollback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setattr("app.database.provision.BootstrapSettings", _no_env_file)
    for name in ("provision", "rollback_owner"):
        monkeypatch.setattr(
            f"app.database.provision.{name}", lambda _settings, n=name: calls.append(n)
        )
    assert main(["--rollback-owner"]) == 0
    assert calls == ["rollback_owner"]
    assert main(["--something-else"]) == 2
    assert calls == ["rollback_owner"]


@pytest.mark.parametrize(
    "reused", ["owner-secret", "runtime-secret", "platform-secret", "schema-secret"]
)
def test_maintenance_password_must_differ_from_the_others(
    monkeypatch: pytest.MonkeyPatch, reused: str
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    monkeypatch.setenv("APP_PLATFORM_PASSWORD", "platform-secret")
    monkeypatch.setenv("APP_OWNER_PASSWORD", "schema-secret")
    monkeypatch.setenv("APP_MAINTENANCE_PASSWORD", reused)
    with pytest.raises(ProvisionError, match="must differ") as info:
        check_maintenance_password(make_settings())
    assert reused not in str(info.value)


def test_maintenance_password_is_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_MAINTENANCE_PASSWORD", "")
    assert check_maintenance_password(make_settings()) is None
    monkeypatch.setenv("APP_MAINTENANCE_PASSWORD", "maintenance-secret")
    assert check_maintenance_password(make_settings()) == "maintenance-secret"


def test_only_the_maintenance_role_may_be_without_login() -> None:
    validate_role_flags(FakeRow(False, False, False), maintenance=True)  # pyright: ignore[reportArgumentType]
    with pytest.raises(ProvisionError, match="NOSUPERUSER"):
        validate_role_flags(FakeRow(True, False, False), maintenance=True)  # pyright: ignore[reportArgumentType]


class FakeConnection:
    """set_passwords ke liye: ALTER ROLE statements pakadta hai."""

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.connection = SimpleNamespace(driver_connection=self)
        self._unsafe_checked = False

    def execute(self, statement: object, params: object = None) -> Any:
        if isinstance(statement, sql.Composed):
            self.statements.append(statement.as_string(None))
            return None
        if params:
            return SimpleNamespace(
                one_or_none=lambda: FakeRow(
                    False, False, params != {"r": "app_maintenance"}
                )
            )
        return SimpleNamespace(scalars=lambda: [])


def test_maintenance_login_follows_the_password() -> None:
    conn = FakeConnection()
    set_passwords(conn, {"app_runtime": "r1", "app_maintenance": "m1"})  # pyright: ignore[reportArgumentType]
    assert conn.statements == [
        "ALTER ROLE \"app_runtime\" PASSWORD 'r1'",
        "ALTER ROLE \"app_maintenance\" LOGIN PASSWORD 'm1'",
    ]
    conn = FakeConnection()
    set_passwords(conn, {"app_maintenance": None})  # pyright: ignore[reportArgumentType]
    assert conn.statements == ['ALTER ROLE "app_maintenance" NOLOGIN PASSWORD NULL']
