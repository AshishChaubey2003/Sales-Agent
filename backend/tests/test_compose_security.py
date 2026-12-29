from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "compose.yaml"
OWNER_VARS = {"POSTGRES_USER", "POSTGRES_PASSWORD"}


def load_services() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]


def test_api_service_has_no_owner_credentials() -> None:
    env = load_services()["api"]["environment"]
    assert OWNER_VARS.isdisjoint(env)
    assert "APP_RUNTIME_PASSWORD" in env


def test_migrate_service_has_owner_credentials_and_is_opt_in() -> None:
    migrate = load_services()["migrate"]
    assert set(migrate["environment"]) >= OWNER_VARS
    assert "APP_RUNTIME_PASSWORD" in migrate["environment"]
    assert migrate["profiles"] == ["migrate"]
    assert migrate["restart"] == "no"
    assert "ports" not in migrate


def test_migrate_service_does_not_reuse_owner_password_as_runtime() -> None:
    env = load_services()["migrate"]["environment"]
    assert env["APP_RUNTIME_PASSWORD"] != env["POSTGRES_PASSWORD"]
