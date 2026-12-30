import pytest
from pydantic import ValidationError

from app.config import BootstrapSettings, Settings


def make_settings() -> Settings:
    # _env_file=None: asli .env ignore karo, sirf test ka environment padho.
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def make_migration_settings() -> BootstrapSettings:
    return BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_runtime_settings_load_without_owner_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # API process ke paas owner user/password hai hi nahi.
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("POSTGRES_USER", raising=False)
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    settings = make_settings()
    assert not hasattr(settings, "postgres_password")
    assert not hasattr(settings, "postgres_user")
    assert settings.app_runtime_password is not None


def test_runtime_settings_ignore_owner_env_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Galti se owner password environment me ho, tab bhi Settings use hold nahi karti.
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    assert "owner-secret" not in repr(make_settings().model_dump())


def test_migration_settings_require_owner_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with pytest.raises(ValidationError):
        make_migration_settings()


def test_values_are_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    settings = make_migration_settings()
    assert settings.postgres_host == "postgres"
    assert settings.postgres_port == 5433
    assert settings.postgres_password.get_secret_value() == "test-password"
    assert make_settings().postgres_port == 5433


def test_password_is_hidden_when_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    settings = make_migration_settings()
    assert "test-password" not in repr(settings)
    assert "runtime-secret" not in repr(settings)
    assert str(settings.postgres_password) == "**********"


def test_get_settings_is_cached_and_needs_no_owner_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.database.dependencies import get_settings

    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    get_settings.cache_clear()
    try:
        assert get_settings() is get_settings()
    finally:
        get_settings.cache_clear()


def test_maintenance_worker_settings_are_bounded_and_audit_purge_is_off() -> None:
    from pydantic import ValidationError  # noqa: PLC0415

    from app.config import MaintenanceSettings  # noqa: PLC0415

    default = MaintenanceSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert default.maintenance_audit_purge_enabled is False
    assert (default.maintenance_interval_seconds, default.maintenance_batch_size) == (
        3600,
        1000,
    )
    for bad in (
        {"maintenance_interval_seconds": 5},
        {"maintenance_batch_size": 0},
        {"maintenance_max_per_tenant": 0},
    ):
        with pytest.raises(ValidationError):
            MaintenanceSettings(_env_file=None, **bad)  # pyright: ignore[reportCallIssue]
