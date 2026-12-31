#!/usr/bin/env python3
"""Check the production env file before anything starts. Prints names, never values.

    python3 scripts/prod/check_env.py [.env.production]

Exit code 0: fine (warnings possible). 1: something must be fixed first.
Standard library only.
"""

import os
import re
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTAINER_UID = 10001  # user `app` in infra/docker/Dockerfile
HOST = re.compile(
    r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]"
)
SECRETS = {
    # name: minimum length
    "POSTGRES_PASSWORD": 24,
    "APP_RUNTIME_PASSWORD": 24,
    "APP_PLATFORM_PASSWORD": 24,
    "APP_OWNER_PASSWORD": 24,
    "APP_MAINTENANCE_PASSWORD": 24,
    "KEYCLOAK_DB_PASSWORD": 24,
    "KEYCLOAK_ADMIN_PASSWORD": 24,
    "PLATFORM_ADMIN_TOKEN": 32,
    "VISITOR_TOKEN_SECRET": 32,
}
LIMITS = (
    "RATE_LIMIT_ADMIN_FAILURES",
    "RATE_LIMIT_LOGIN_FAILURES",
    "RATE_LIMIT_USER_REQUESTS",
    "RATE_LIMIT_USER_DENIALS",
    "RATE_LIMIT_USER_MESSAGES",
    "RATE_LIMIT_VISITOR_SESSIONS",
    "RATE_LIMIT_VISITOR_REQUESTS",
    "RATE_LIMIT_VISITOR_TENANT_MESSAGES",
)
# Set only by scripts/prod_stack_smoke.sh in CI: allows a reserved test name and
# Caddy's own test certificates. Useless on a server: no browser would trust it.
CI_TEST = os.environ.get("SALES_AGENT_CI_TEST") == "1" and "CI" in os.environ
UUID = re.compile(r"[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)
ACME = re.compile(r"https://acme(-staging)?-v02\.api\.letsencrypt\.org/directory")
EXAMPLE_HOST = re.compile(r"(^|\.)example(\.(com|net|org))?$|\.(test|invalid)$")


def host_problem(host: str) -> str | None:
    if "://" in host or "/" in host or ":" in host:
        return "must be only the name, without https://, a port or a path"
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return "must be a public name, not a local one"
    if EXAMPLE_HOST.search(host) and not CI_TEST:
        return "is still an example name"
    if re.fullmatch(r"[0-9.]+", host):
        return "must be a name, not an IP address (certificates need a name)"
    if not HOST.fullmatch(host):
        return "is not a valid lowercase hostname"
    return None


def parse(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            name, _, value = line.partition("=")
            values[name.strip()] = value.strip()
    return values


def _check_secrets(values: dict[str, str]) -> list[str]:
    errors: list[str] = []
    seen: dict[str, str] = {}
    for name, minimum in SECRETS.items():
        value = values.get(name, "")
        if len(value) < minimum:
            errors.append(f"{name} is missing or shorter than {minimum} characters")
            continue
        if "change-me" in value.lower() or "example" in value.lower():
            errors.append(f"{name} is still an example value")
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", value):
            errors.append(f"{name} may only hold letters, digits, - and _")
        if value in seen:
            errors.append(f"{name} equals {seen[value]}; every secret must differ")
        seen[value] = name
    return errors


def _check_chat(values: dict[str, str]) -> tuple[list[str], list[str]]:
    tenant, key = values.get("CHAT_TENANT_ID", ""), values.get("CHAT_PUBLIC_KEY", "")
    if tenant and not UUID.fullmatch(tenant):
        return ["CHAT_TENANT_ID must be a tenant id (UUID)"], []
    if key and not re.fullmatch(r"[A-Za-z0-9_\-]{32,128}", key):
        return ["CHAT_PUBLIC_KEY does not look like a widget key"], []
    if not tenant or not key:
        return [], [
            "CHAT_TENANT_ID or CHAT_PUBLIC_KEY is empty: the chat page is not ready yet"
        ]
    return [], []


def check(values: dict[str, str]) -> tuple[list[str], list[str]]:
    errors, warnings = _check_chat(values)
    problem = host_problem(values.get("PUBLIC_HOST", ""))
    if problem:
        errors.append(f"PUBLIC_HOST {problem}")
    errors += _check_secrets(values)

    for name in LIMITS:
        value = values.get(name, "")
        if value and not re.fullmatch(r"[1-9][0-9]{0,4}", value):
            errors.append(f"{name} must be a whole number from 1")

    if values.get("CADDY_GLOBAL_OPTIONS") and not CI_TEST:
        errors.append("CADDY_GLOBAL_OPTIONS is only for the CI test; leave it out")
    ca = values.get("ACME_CA", "")
    if ca and not ACME.fullmatch(ca):
        errors.append("ACME_CA must be a Let's Encrypt address")
    if "staging" in ca:
        warnings.append("ACME_CA is the staging service: browsers will show a warning")
    for name in ("TRUSTED_PROXY_IPS", "FORWARDED_ALLOW_IPS"):
        if name in values:
            errors.append(f"{name} is fixed in compose.prod.yaml; remove it here")

    key_file = values.get("DATA_KEYS_FILE", "")
    if not key_file.startswith("/"):
        errors.append("DATA_KEYS_FILE must be a full path")
    elif Path(key_file).is_relative_to(ROOT):
        errors.append("DATA_KEYS_FILE must be outside the repository")

    for name in ("GROQ_API_KEY", "GROQ_MODEL"):
        if not values.get(name):
            warnings.append(f"{name} is empty: the assistant will not answer")
    if not values.get("CLOUDFLARE_TUNNEL_TOKEN"):
        warnings.append(
            "CLOUDFLARE_TUNNEL_TOKEN is empty: the Cloudflare tunnel will not start "
            "(the stack has no public ingress)"
        )
    return errors, warnings


def check_files(env_file: Path, values: dict[str, str]) -> list[str]:
    errors: list[str] = []
    if env_file.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        errors.append(f"{env_file} can be read by other users: chmod 600 it")
    key_file = Path(values.get("DATA_KEYS_FILE", ""))
    if not key_file.is_absolute():
        return errors
    try:
        info = key_file.stat()
    except FileNotFoundError:
        # Docker would silently create a directory with this name.
        errors.append("the file in DATA_KEYS_FILE does not exist")
        return errors
    except PermissionError:
        errors.append("the folder of DATA_KEYS_FILE cannot be opened")
        return errors
    if not stat.S_ISREG(info.st_mode):
        errors.append("DATA_KEYS_FILE is not a file")
    elif info.st_uid != CONTAINER_UID or info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        errors.append(f"the key file must belong to uid {CONTAINER_UID}, mode 0600")
    return errors


def main(argv: list[str]) -> int:
    env_file = Path(argv[0]) if argv else ROOT / ".env.production"
    if not env_file.is_file():
        print(f"ERROR: {env_file} does not exist", file=sys.stderr)
        return 1
    values = parse(env_file.read_text(encoding="utf-8"))
    errors, warnings = check(values)
    errors += check_files(env_file, values)
    for text in warnings:
        print(f"warning: {text}")
    for text in errors:
        print(f"ERROR: {text}", file=sys.stderr)
    print("production settings: " + ("NOT OK" if errors else "ok"))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
