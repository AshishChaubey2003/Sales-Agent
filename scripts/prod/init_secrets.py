#!/usr/bin/env python3
"""Create the production env file and the encryption key file. Run once, on the server.

    sudo python3 scripts/prod/init_secrets.py --host YOUR-PUBLIC-NAME

* Every password and token is new and random. Nothing comes from a development .env.
* No secret is printed. The Groq key is typed at a hidden prompt (Enter = later).
* It never overwrites: if either file, or a database volume of an earlier
  installation, already exists, it stops and changes nothing.

LOSING THE KEY FILE MEANS LOSING THE DATA: saved leads and messages cannot be
decrypted without it, not even from a perfect database backup. Run
scripts/prod/backup_secrets.sh right after this and keep the result off the server.

Standard library only, so it runs on a fresh Ubuntu.
"""

import argparse
import base64
import getpass
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_env import CONTAINER_UID, ROOT, SECRETS, host_problem  # noqa: E402

VOLUMES = ("sales-agent-prod_postgres_data", "sales-agent-prod_keycloak_db_data")


class Stop(Exception):
    """A reason to stop, without any secret in it."""


def key_document() -> str:
    """The format app/crypto/keys.py reads: two independent 32-byte keys."""

    def section(name: str) -> dict[str, object]:
        material = base64.b64encode(secrets.token_bytes(32)).decode()
        return {"current": name, "items": {name: {"material": material}}}

    document = {"version": 1, "keys": section("d1"), "index_root": section("i1")}
    return json.dumps(document, indent=2) + "\n"


def fill_template(template: str, values: dict[str, str]) -> str:
    left = dict(values)
    out: list[str] = []
    for line in template.splitlines():
        match = re.match(r"([A-Z0-9_]+)=", line)
        name = match[1] if match else ""
        out.append(f"{name}={left.pop(name)}" if name in left else line)
    if left:
        raise Stop(f"the template has no line for {', '.join(sorted(left))}")
    return "\n".join(out) + "\n"


def write_new(path: Path, text: str, uid: int, gid: int) -> None:
    """0600 from the first byte. O_EXCL: never replaces an existing file."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chown(path, uid, gid)


def old_volumes() -> list[str]:
    if shutil.which("docker") is None:
        return []
    return [
        name
        for name in VOLUMES
        if subprocess.run(
            ["docker", "volume", "inspect", name], capture_output=True, check=False
        ).returncode
        == 0
    ]


def ask_groq_key() -> str:
    key = getpass.getpass("Groq API key (hidden, Enter to add it later): ").strip()
    if key and not re.fullmatch(r"[A-Za-z0-9_\-]{20,200}", key):
        raise Stop("this does not look like a Groq key")
    return key


def create(args: argparse.Namespace) -> None:
    host = args.host.strip().lower()
    problem = host_problem(host)
    if problem:
        raise Stop(f"--host {problem}")
    if os.geteuid() != 0:
        raise Stop("run it with sudo: the key file must belong to the container user")
    for path in (args.env_file, args.key_file):
        if path.exists():
            raise Stop(f"{path} already exists. Nothing was changed.")
    volumes = old_volumes()
    if volumes:
        raise Stop(
            "database volumes of an earlier installation exist "
            f"({', '.join(volumes)}). "
            "New passwords and keys would not fit them. Restore the old env and key "
            "file from your secrets backup instead. Nothing was changed."
        )
    values = {name: secrets.token_urlsafe(36) for name in SECRETS}
    values["PUBLIC_HOST"] = host
    values["DATA_KEYS_FILE"] = str(args.key_file)
    values["GROQ_API_KEY"] = "" if args.no_prompt else ask_groq_key()
    values["GROQ_MODEL"] = args.groq_model.strip()
    values["BACKUP_AGE_RECIPIENT"] = args.backup_recipient.strip()
    template = (ROOT / ".env.production.example").read_text(encoding="utf-8")
    env_text = fill_template(template, values)

    # The person behind sudo works with the env file, so it belongs to them.
    uid = int(os.environ.get("SUDO_UID", "0"))
    gid = int(os.environ.get("SUDO_GID", "0"))
    # 0711: others may open the file by its name (its own mode decides), not list.
    args.key_file.parent.mkdir(mode=0o711, parents=True, exist_ok=True)
    write_new(args.key_file, key_document(), CONTAINER_UID, CONTAINER_UID)
    write_new(args.env_file, env_text, uid, gid)
    print(f"created {args.env_file} (owner uid {uid}, mode 0600)")
    print(f"created {args.key_file} (owner uid {CONTAINER_UID}, mode 0600)")
    print("NEXT: copy both, encrypted: sudo bash scripts/prod/backup_secrets.sh")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="create new production secrets (never overwrites)"
    )
    parser.add_argument("--host", required=True, help="public hostname, no https://")
    parser.add_argument("--groq-model", default="", help="Groq model id")
    parser.add_argument("--backup-recipient", default="", help="age public key")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env.production")
    parser.add_argument(
        "--key-file", type=Path, default=Path("/etc/sales-agent/data-keys.json")
    )
    parser.add_argument(
        "--no-prompt", action="store_true", help="do not ask for the Groq key"
    )
    try:
        create(parser.parse_args())
    except Stop as error:
        print(f"STOPPED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
