import pytest

from app.config import BootstrapSettings, MaintenanceSettings, Settings
from app.database.session import (
    build_database_url,
    build_maintenance_database_url,
    build_runtime_database_url,
    create_db_engine,
)


def make_settings() -> Settings:
    # _env_file=None: asli .env ignore karo, sirf test ka environment padho.
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def make_migration_settings() -> BootstrapSettings:
    return BootstrapSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_url_is_built_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    url = build_database_url(make_migration_settings())
    assert url.render_as_string(hide_password=True) == (
        "postgresql+psycopg://app_user:***@postgres:5433/voice_sales_agent"
    )


def test_special_characters_in_password_are_encoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "p@ss/word#1")
    url = build_database_url(make_migration_settings())
    assert "p%40ss%2Fword%231" in url.render_as_string(hide_password=False)


def test_engine_is_created_without_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    engine = create_db_engine(build_database_url(make_migration_settings()))
    assert engine.url.host == "localhost"
    engine.dispose()


def test_runtime_url_uses_runtime_role(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    url = build_runtime_database_url(make_settings())
    assert url.username == "app_runtime"
    assert url.password == "runtime-secret"


def test_runtime_url_never_uses_owner_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.setenv("APP_RUNTIME_PASSWORD", "runtime-secret")
    url = build_runtime_database_url(make_settings())
    assert "owner-secret" not in url.render_as_string(hide_password=False)


def test_runtime_url_fails_without_runtime_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    monkeypatch.delenv("APP_RUNTIME_PASSWORD", raising=False)
    with pytest.raises(ValueError):
        build_runtime_database_url(make_settings())


def test_maintenance_url_uses_maintenance_role(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_MAINTENANCE_PASSWORD", "m-secret")
    settings = MaintenanceSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    url = build_maintenance_database_url(settings)
    assert url.username == "app_maintenance"
    assert url.password == "m-secret"


def test_maintenance_url_fails_without_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_MAINTENANCE_PASSWORD", "")
    settings = MaintenanceSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    with pytest.raises(ValueError, match="APP_MAINTENANCE_PASSWORD"):
        build_maintenance_database_url(settings)
