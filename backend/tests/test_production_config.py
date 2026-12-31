"""Production files (Compose, realm, env check, secret generator) ke niyam.

Asli containers ke saath poora stack CI job "Production stack" chalata hai.
"""

import importlib.util
import json
import os
import re
import socket
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from app.crypto.keys import load_key_provider

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "compose.prod.yaml"
SCRIPTS = ROOT / "scripts" / "prod"
CADDY_ADDRESS = "172.30.10.10"


def load_script(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_env = load_script(SCRIPTS / "check_env.py")
init_secrets = load_script(SCRIPTS / "init_secrets.py")
render_realm = load_script(ROOT / "infra" / "keycloak" / "render_realm.py")


@pytest.fixture(scope="module")
def services() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]


@pytest.fixture(scope="module")
def networks() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["networks"]


def names(value: object) -> set[str]:
    return set(value) if isinstance(value, list | dict) else set()


# ---- Compose ----------------------------------------------------------------------
def test_only_caddy_publishes_and_only_80_and_443(services: dict) -> None:
    published = {name: s["ports"] for name, s in services.items() if "ports" in s}
    # Loopback only: nothing on the public interface (the tunnel is the ingress).
    assert published == {"web": ["127.0.0.1:80:80/tcp", "127.0.0.1:443:443/tcp"]}


def test_databases_and_logins_are_only_on_internal_networks(
    services: dict, networks: dict
) -> None:
    internal = {name for name, n in networks.items() if n and n.get("internal")}
    assert internal == {"proxy", "data", "authdb"}
    outside = {name for name, s in services.items() if names(s["networks"]) - internal}
    # Caddy: visitors aur certificate. API: Groq. cloudflared: outbound tunnel to
    # Cloudflare. Aur kisi ko internet nahi.
    assert outside == {"web", "api", "cloudflared"}
    # Caddy database tak nahi pahunch sakta.
    assert names(services["web"]["networks"]) == {"public", "proxy"}
    assert names(services["postgres"]["networks"]) == {"data"}
    assert names(services["redis"]["networks"]) == {"data"}
    assert names(services["keycloak-db"]["networks"]) == {"authdb"}


def test_only_caddys_fixed_address_is_trusted(services: dict, networks: dict) -> None:
    assert services["web"]["networks"]["proxy"]["ipv4_address"] == CADDY_ADDRESS
    assert services["api"]["environment"]["FORWARDED_ALLOW_IPS"] == CADDY_ADDRESS
    keycloak = services["keycloak"]["environment"]
    assert keycloak["KC_PROXY_TRUSTED_ADDRESSES"] == CADDY_ADDRESS
    # Bina fixed address wale containers upar ke hisse se address lete hain.
    config = networks["proxy"]["ipam"]["config"][0]
    assert config == {"subnet": "172.30.10.0/24", "ip_range": "172.30.10.128/25"}
    fixed = [
        s["networks"]["proxy"]["ipv4_address"]
        for s in services.values()
        if isinstance(s["networks"], dict) and "proxy" in s["networks"]
    ]
    assert len(fixed) == len(set(fixed))


def test_every_service_is_hardened_limited_and_logged(services: dict) -> None:
    for name, service in services.items():
        assert service["cap_drop"] == ["ALL"], name
        assert service["security_opt"] == ["no-new-privileges:true"], name
        assert service["logging"]["options"] == {"max-size": "10m", "max-file": "3"}
        assert re.fullmatch(r"\d+m", service["mem_limit"]), name
        assert "privileged" not in service, name
    always = [s for s in services.values() if "profiles" not in s]
    total = sum(int(s["mem_limit"][:-1]) for s in always)
    # 4 GB server: system, Docker aur ek one-off job ke liye jagah bachni chahiye.
    assert total <= 3072


def test_long_running_services_restart_and_have_a_health_check(services: dict) -> None:
    always = {name for name, s in services.items() if "profiles" not in s}
    assert always == {
        "web",
        "api",
        "maintenance-worker",
        "postgres",
        "redis",
        "keycloak",
        "keycloak-db",
    }
    for name in always:
        assert services[name]["restart"] == "unless-stopped"
        assert "stop_grace_period" in services[name]
        if name != "api":  # API ka health check Dockerfile me hai
            assert "healthcheck" in services[name], name
    # cloudflared is profiled (tunnel) but long-running: it must restart and be
    # health-checked, unlike the one-off jobs below.
    assert services["cloudflared"]["restart"] == "unless-stopped"
    assert "healthcheck" in services["cloudflared"]
    for name in set(services) - always - {"cloudflared"}:
        assert services[name]["restart"] == "no"


def test_each_database_password_goes_only_where_it_is_needed(services: dict) -> None:
    def holders(variable: str) -> set[str]:
        return {n for n, s in services.items() if variable in s.get("environment", {})}

    assert holders("POSTGRES_PASSWORD") == {
        "postgres",
        "keycloak-db",
        "db-bootstrap",
        "first-owner",
    }
    assert holders("APP_OWNER_PASSWORD") == {"db-bootstrap", "migrate"}
    assert holders("APP_MAINTENANCE_PASSWORD") == {"db-bootstrap", "maintenance-worker"}
    assert holders("APP_RUNTIME_PASSWORD") == {"api", "db-bootstrap"}
    assert holders("GROQ_API_KEY") == {"api"}
    assert holders("PLATFORM_ADMIN_TOKEN") == {"api", "first-owner"}


def test_api_is_in_production_mode_with_conservative_limits(services: dict) -> None:
    env = services["api"]["environment"]
    assert env["APP_ENV"] == "production"
    assert env["LLM_PROVIDER"] == "groq"
    assert env["KEYCLOAK_AUDIENCE"] == "sales-agent-api"
    limit = re.fullmatch(r"\$\{\w+:-(\d+)\}", env["RATE_LIMIT_VISITOR_TENANT_MESSAGES"])
    assert limit is not None and int(limit[1]) <= 10
    assert services["api"]["read_only"] is True


def test_maintenance_worker_stays_a_dry_run(services: dict) -> None:
    worker = services["maintenance-worker"]
    assert worker["command"][-1] == "loop"
    assert "--apply" not in json.dumps(services)
    assert worker["environment"]["MAINTENANCE_AUDIT_PURGE_ENABLED"] == "false"


def test_keycloak_runs_in_production_mode(services: dict) -> None:
    keycloak = services["keycloak"]
    assert keycloak["command"] == ["start", "--optimized", "--import-realm"]
    assert services["keycloak-console"]["command"] == ["start", "--optimized"]
    env = keycloak["environment"]
    assert env["KC_HOSTNAME"] == "https://${PUBLIC_HOST}/kc"
    assert "-Xmx512m" in env["JAVA_OPTS_KC_HEAP"]
    # Development wala stack hi localhost janta hai; tunnel wala console apvaad hai.
    for name, service in services.items():
        if name != "keycloak-console":
            assert "localhost" not in json.dumps(service.get("environment", {})), name


def test_keycloak_health_check_is_false_while_it_starts(services: dict) -> None:
    """DOWN jawab me bhi kuch hisson ka "UP" hota hai; faisla HTTP status ka hai."""
    check = services["keycloak"]["healthcheck"]["test"]
    assert services["keycloak-console"]["healthcheck"]["test"] == check
    script = check[-1].replace("$$", "$")
    body = '{"status": "%s", "checks": [{"name": "x", "status": "UP"}]}'
    for status, body_status, healthy in (
        ("503 Service Unavailable", "DOWN", False),
        ("200 OK", "UP", True),
    ):
        reply = f"HTTP/1.1 {status}\r\n\r\n{body % body_status}"
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            process = subprocess.Popen(
                ["bash", "-c", script.replace("/9000", f"/{port}")]
            )
            connection, _ = server.accept()
            with connection:
                assert b"GET /kc/health/ready " in connection.recv(4096)
                connection.sendall(reply.encode())
                assert (process.wait(timeout=10) == 0) is healthy


def test_images_use_the_same_versions_as_development(services: dict) -> None:
    development = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    for name in ("postgres", "redis", "keycloak-db"):
        assert services[name]["image"] == development["services"][name]["image"]
    dockerfile = (ROOT / "infra/keycloak/Dockerfile").read_text(encoding="utf-8")
    image = development["services"]["keycloak"]["image"]
    assert dockerfile.count(f"FROM {image}") == 2


# ---- realm ------------------------------------------------------------------------
def test_production_realm_changes_only_the_dashboard_addresses() -> None:
    source = json.loads(
        (ROOT / "infra/keycloak/realm-export.json").read_text(encoding="utf-8")
    )
    realm = render_realm.render(source)
    origin = "${SALES_AGENT_PUBLIC_ORIGIN}"
    client = next(c for c in realm["clients"] if c["clientId"] == "sales-agent-admin")
    assert client["redirectUris"] == [f"{origin}/admin/"]
    assert client["webOrigins"] == [origin]
    assert client["attributes"]["pkce.code.challenge.method"] == "S256"
    assert "localhost" not in json.dumps(realm)
    original = next(c for c in source["clients"] if c["clientId"] == client["clientId"])
    client["redirectUris"] = original["redirectUris"]
    client["webOrigins"] = original["webOrigins"]
    del client["attributes"]["post.logout.redirect.uris"]
    assert realm == source


def test_realm_with_another_local_address_is_refused() -> None:
    realm = json.loads(
        (ROOT / "infra/keycloak/realm-export.json").read_text(encoding="utf-8")
    )
    realm["clients"][0]["rootUrl"] = "http://localhost:3000"
    with pytest.raises(ValueError, match="local address"):
        render_realm.render(realm)


# ---- settings check ---------------------------------------------------------------
def good_values() -> dict[str, str]:
    values = {name: f"{name.lower()}-{'x' * 40}" for name in check_env.SECRETS}
    return values | {
        "PUBLIC_HOST": "my-sales-agent.duckdns.org",
        "DATA_KEYS_FILE": "/etc/sales-agent/data-keys.json",
        "GROQ_API_KEY": "k" * 30,
        "GROQ_MODEL": "some/model",
        "CHAT_TENANT_ID": "7906983d-fc62-417d-a372-1c2e1b8e8c56",
        "CHAT_PUBLIC_KEY": "p" * 43,
        "CLOUDFLARE_TUNNEL_TOKEN": "t" * 40,
    }


def test_good_settings_pass_without_a_warning() -> None:
    assert check_env.check(good_values()) == ([], [])


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"PUBLIC_HOST": ""}, "PUBLIC_HOST"),
        ({"PUBLIC_HOST": "localhost"}, "public name"),
        ({"PUBLIC_HOST": "https://a.duckdns.org"}, "without https"),
        ({"PUBLIC_HOST": "13.200.1.2"}, "not an IP"),
        ({"PUBLIC_HOST": "sales.example.com"}, "example name"),
        ({"PUBLIC_HOST": "Bad_Host.org"}, "valid lowercase"),
        ({"POSTGRES_PASSWORD": "short"}, "POSTGRES_PASSWORD"),
        ({"VISITOR_TOKEN_SECRET": "v" * 31}, "VISITOR_TOKEN_SECRET"),
        ({"APP_OWNER_PASSWORD": "change-me-" + "x" * 30}, "example value"),
        ({"APP_OWNER_PASSWORD": "a$b" + "x" * 30}, "letters, digits"),
        ({"RATE_LIMIT_VISITOR_SESSIONS": "0"}, "whole number"),
        ({"CADDY_GLOBAL_OPTIONS": "local_certs"}, "CI test"),
        ({"ACME_CA": "https://evil.org/directory"}, "Let's Encrypt"),
        ({"TRUSTED_PROXY_IPS": "*"}, "fixed in compose.prod.yaml"),
        ({"DATA_KEYS_FILE": "keys.json"}, "full path"),
        ({"DATA_KEYS_FILE": str(ROOT / "keys.json")}, "outside the repository"),
        ({"CHAT_TENANT_ID": "demo"}, "UUID"),
        ({"CHAT_PUBLIC_KEY": "short"}, "widget key"),
    ],
)
def test_bad_settings_are_refused(change: dict[str, str], expected: str) -> None:
    errors, _ = check_env.check(good_values() | change)
    assert len(errors) == 1
    assert expected in errors[0]


def test_equal_secrets_are_refused_and_values_are_never_printed() -> None:
    values = good_values()
    values["APP_OWNER_PASSWORD"] = values["APP_RUNTIME_PASSWORD"]
    errors, _ = check_env.check(values)
    assert errors == [
        "APP_OWNER_PASSWORD equals APP_RUNTIME_PASSWORD; every secret must differ"
    ]
    assert values["APP_OWNER_PASSWORD"] not in " ".join(errors)


def test_missing_ai_or_chat_values_only_warn() -> None:
    empty = dict.fromkeys(
        ("GROQ_API_KEY", "GROQ_MODEL", "CHAT_TENANT_ID", "CHAT_PUBLIC_KEY"), ""
    )
    errors, warnings = check_env.check(good_values() | empty)
    assert errors == []
    assert len(warnings) == 3


def test_open_or_missing_files_are_refused(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("x=1")
    env_file.chmod(0o644)
    missing = {"DATA_KEYS_FILE": str(tmp_path / "none.json")}
    errors = check_env.check_files(env_file, missing)
    assert len(errors) == 2
    folder = {"DATA_KEYS_FILE": str(tmp_path)}
    env_file.chmod(0o600)
    assert check_env.check_files(env_file, folder) == ["DATA_KEYS_FILE is not a file"]


# ---- secret generator -------------------------------------------------------------
def test_generated_env_passes_the_check_and_every_secret_is_new() -> None:
    template = (ROOT / ".env.production.example").read_text(encoding="utf-8")
    secrets = {
        name: init_secrets.secrets.token_urlsafe(36) for name in check_env.SECRETS
    }
    text = init_secrets.fill_template(
        template, secrets | {"PUBLIC_HOST": "demo.duckdns.org"}
    )
    values = check_env.parse(text)
    errors, _ = check_env.check(values)
    assert errors == []
    assert {name: values[name] for name in secrets} == secrets
    with pytest.raises(init_secrets.Stop, match="NOT_THERE"):
        init_secrets.fill_template(template, {"NOT_THERE": "1"})


def test_template_holds_no_secret() -> None:
    template = (ROOT / ".env.production.example").read_text(encoding="utf-8")
    values = check_env.parse(template)
    assert all(values[name] == "" for name in check_env.SECRETS)
    assert values["GROQ_API_KEY"] == values["PUBLIC_HOST"] == ""


def test_generated_key_file_is_accepted_by_the_app(tmp_path: Path) -> None:
    path = tmp_path / "data-keys.json"
    init_secrets.write_new(path, init_secrets.key_document(), os.getuid(), os.getgid())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    provider = load_key_provider(path)
    assert provider.data_key_ids() == {"d1"}
    assert init_secrets.key_document() != path.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        init_secrets.write_new(path, "{}", os.getuid(), os.getgid())


@pytest.mark.skipif(os.geteuid() == 0, reason="as root it would go on")
def test_generator_stops_without_sudo(tmp_path: Path) -> None:
    done = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "init_secrets.py"),
            "--host=demo.duckdns.org",
            f"--env-file={tmp_path / 'env'}",
            f"--key-file={tmp_path / 'keys.json'}",
            "--no-prompt",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert "sudo" in done.stderr
    assert list(tmp_path.iterdir()) == []


# ---- wrapper ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "command",
    ["down -v", "down --volumes", "rm -fsv api", "rm -v", "down --timeout 5 -v"],
)
def test_wrapper_refuses_to_delete_volumes(command: str) -> None:
    done = subprocess.run(
        ["bash", str(SCRIPTS / "compose.sh"), *command.split()],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert "would delete the databases" in done.stderr


def test_no_script_or_guide_tells_anyone_to_delete_volumes() -> None:
    files = [*SCRIPTS.glob("*.sh"), *(ROOT / "docs" / "deployment").glob("*.md")]
    assert len(files) > 5
    bad = re.compile(
        r"^\s*(\$ |sudo )*(docker compose|bash \S*compose\.sh).*down.*\s-v"
    )
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            assert not bad.match(line), f"{path.name}: {line}"
