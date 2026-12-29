import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from app.config import MigrationSettings, Settings
from app.database.provision import provision
from app.database.session import build_runtime_database_url

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)


def owner_settings() -> MigrationSettings:
    return MigrationSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


def runtime_settings() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def current_user_via_runtime(settings: Settings) -> str:
    engine = create_engine(build_runtime_database_url(settings))
    try:
        with engine.connect() as conn:
            return str(conn.execute(text("SELECT current_user")).scalar_one())
    finally:
        engine.dispose()


def test_provision_is_repeatable_and_runtime_role_can_log_in() -> None:
    provision(owner_settings())
    provision(owner_settings())  # dobara chalana safe hai
    assert current_user_via_runtime(runtime_settings()) == "app_runtime"


def test_provision_rotates_runtime_password(monkeypatch: pytest.MonkeyPatch) -> None:
    original = os.environ["APP_RUNTIME_PASSWORD"]
    rotated = original + "-rotated"
    try:
        monkeypatch.setenv("APP_RUNTIME_PASSWORD", rotated)
        provision(owner_settings())
        assert current_user_via_runtime(runtime_settings()) == "app_runtime"
        # Purana password ab kaam nahi karta.
        monkeypatch.setenv("APP_RUNTIME_PASSWORD", original)
        with pytest.raises(OperationalError):
            current_user_via_runtime(runtime_settings())
    finally:
        # Role ko wapas original password par laao taaki baaki tests chalein.
        monkeypatch.setenv("APP_RUNTIME_PASSWORD", original)
        provision(owner_settings())


def test_special_characters_in_runtime_password_are_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = os.environ["APP_RUNTIME_PASSWORD"]
    try:
        monkeypatch.setenv("APP_RUNTIME_PASSWORD", "p'a\"s;s--\\w%d")
        provision(owner_settings())
        assert current_user_via_runtime(runtime_settings()) == "app_runtime"
    finally:
        monkeypatch.setenv("APP_RUNTIME_PASSWORD", original)
        provision(owner_settings())
