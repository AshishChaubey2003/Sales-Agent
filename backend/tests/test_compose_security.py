import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "compose.yaml"
REALM = ROOT / "infra" / "keycloak" / "realm-export.json"
OWNER_VARS = {"POSTGRES_USER", "POSTGRES_PASSWORD"}


def load_services() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]


def test_api_service_has_no_owner_credentials() -> None:
    env = load_services()["api"]["environment"]
    assert OWNER_VARS.isdisjoint(env)
    assert "APP_RUNTIME_PASSWORD" in env


def test_platform_password_is_optional_and_only_for_api_and_migrate() -> None:
    services = load_services()
    users = {
        name
        for name, service in services.items()
        if "APP_PLATFORM_PASSWORD" in service.get("environment", {})
    }
    assert users == {"api", "migrate"}
    env = services["api"]["environment"]
    assert env["APP_PLATFORM_PASSWORD"] == "${APP_PLATFORM_PASSWORD:-}"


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


def load_realm() -> dict:
    return json.loads(REALM.read_text(encoding="utf-8"))


def test_keycloak_is_opt_in_pinned_and_local_only() -> None:
    services = load_services()
    keycloak = services["keycloak"]
    assert keycloak["profiles"] == services["keycloak-db"]["profiles"] == ["auth"]
    assert keycloak["image"] == "quay.io/keycloak/keycloak:26.8.4"
    assert all(port.startswith("127.0.0.1:") for port in keycloak["ports"])
    assert "ports" not in services["keycloak-db"]


def test_keycloak_has_own_database_and_no_app_credentials() -> None:
    services = load_services()
    env = services["keycloak"]["environment"]
    assert env["KC_DB_URL"] == "jdbc:postgresql://keycloak-db:5432/keycloak"
    volumes = services["keycloak-db"]["volumes"]
    assert "keycloak_db_data:/var/lib/postgresql/data" in volumes
    assert env["KC_DB_PASSWORD"] == "${KEYCLOAK_DB_PASSWORD:-}"
    assert OWNER_VARS.isdisjoint(env)


def test_realm_export_has_no_users_or_secrets() -> None:
    realm = load_realm()
    assert "users" not in realm
    assert "components" not in realm  # signing keys yahan hote hain
    text = REALM.read_text(encoding="utf-8")
    for marker in ('"secret"', '"privateKey"', '"credentials": [', "**********"):
        assert marker not in text


def test_realm_requires_totp_for_mfa_role() -> None:
    realm = load_realm()
    assert realm["browserFlow"] == "browser-mfa"
    assert "mfa-required" in {role["name"] for role in realm["roles"]["realm"]}
    flows = {flow["alias"]: flow for flow in realm["authenticationFlows"]}
    required_otp = {
        step.get("authenticator"): step
        for step in flows["browser-mfa required OTP"]["authenticationExecutions"]
    }
    assert required_otp["auth-otp-form"]["requirement"] == "REQUIRED"
    condition = required_otp["conditional-user-role"]
    assert condition["authenticatorConfig"] == "mfa-role-present"
    configs = {c["alias"]: c["config"] for c in realm["authenticatorConfig"]}
    expected = {"condUserRole": "mfa-required", "negate": "false"}
    assert configs["mfa-role-present"] == expected


def test_realm_clients_block_password_grant_and_require_pkce() -> None:
    clients = {client["clientId"]: client for client in load_realm()["clients"]}
    for name in ("admin-cli", "sales-agent-admin", "sales-agent-api"):
        assert clients[name]["directAccessGrantsEnabled"] is False
    web = clients["sales-agent-admin"]
    assert web["publicClient"] is True
    assert web["implicitFlowEnabled"] is False
    assert web["attributes"]["pkce.code.challenge.method"] == "S256"
    assert load_realm()["registrationAllowed"] is False
