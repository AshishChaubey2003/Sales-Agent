import pytest
from pydantic import ValidationError

from app.config import Settings


def make_settings() -> Settings:
    # _env_file=None: asli .env ignore karo, sirf test ka environment padho.
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_missing_password_raises_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with pytest.raises(ValidationError):
        make_settings()


def test_values_are_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    settings = make_settings()
    assert settings.postgres_host == "postgres"
    assert settings.postgres_port == 5433
    assert settings.postgres_password.get_secret_value() == "test-password"


def test_password_is_hidden_when_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    settings = make_settings()
    assert "test-password" not in repr(settings)
    assert str(settings.postgres_password) == "**********"
