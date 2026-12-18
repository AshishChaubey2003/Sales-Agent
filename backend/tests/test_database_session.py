import pytest

from app.config import Settings
from app.database.session import build_database_url, create_db_engine


def make_settings() -> Settings:
    # _env_file=None: asli .env ignore karo, sirf test ka environment padho.
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_url_is_built_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    url = build_database_url(make_settings())
    assert url.render_as_string(hide_password=True) == (
        "postgresql+psycopg://app_user:***@postgres:5433/voice_sales_agent"
    )


def test_special_characters_in_password_are_encoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "p@ss/word#1")
    url = build_database_url(make_settings())
    assert "p%40ss%2Fword%231" in url.render_as_string(hide_password=False)


def test_engine_is_created_without_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-password")
    engine = create_db_engine(make_settings())
    assert engine.url.host == "localhost"
    engine.dispose()
