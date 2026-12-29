import pytest

from app.config import MigrationSettings
from app.database.provision import (
    ProvisionError,
    check_credentials,
    main,
    validate_role_flags,
)


def make_settings() -> MigrationSettings:
    return MigrationSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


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


def test_main_fails_safely_without_owner_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    monkeypatch.chdir("/")  # asli .env yahan nahi milti
    monkeypatch.setattr("app.database.provision.MigrationSettings", _no_env_file)
    assert main() == 2
    err = capsys.readouterr().err
    assert "POSTGRES_PASSWORD" in err
    assert "runtime-secret" not in err


def test_main_fails_safely_without_runtime_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.delenv("APP_RUNTIME_PASSWORD", raising=False)
    monkeypatch.setattr("app.database.provision.MigrationSettings", _no_env_file)
    assert main() == 1
    err = capsys.readouterr().err
    assert "APP_RUNTIME_PASSWORD is required" in err
    assert "owner-secret" not in err


def _no_env_file() -> MigrationSettings:
    return MigrationSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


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
    monkeypatch.setattr("app.database.provision.MigrationSettings", _no_env_file)
    monkeypatch.setattr("app.database.provision.provision", lambda _settings: None)
    assert main() == 0
    assert "runtime role configured" in capsys.readouterr().out


def test_main_reports_provision_failure_without_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setattr("app.database.provision.MigrationSettings", _no_env_file)

    def boom(_settings: MigrationSettings) -> None:
        raise ProvisionError("runtime role must be NOSUPERUSER and NOBYPASSRLS")

    monkeypatch.setattr("app.database.provision.provision", boom)
    assert main() == 1
    err = capsys.readouterr().err
    assert "NOSUPERUSER" in err
    assert "owner-secret" not in err
