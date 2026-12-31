"""Turn the development realm into the production realm.

Usage: python render_realm.py realm-export.json production-realm.json

There is one source of truth: realm-export.json. Only the addresses of the dashboard
client change. `${SALES_AGENT_PUBLIC_ORIGIN}` is filled in by Keycloak itself when it
imports the realm, so the image holds no hostname. Standard library only.
"""

import json
import sys
from pathlib import Path
from typing import Any

ORIGIN = "${SALES_AGENT_PUBLIC_ORIGIN}"
DASHBOARD = "sales-agent-admin"


def render(realm: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(realm))
    clients = [c for c in out["clients"] if c["clientId"] == DASHBOARD]
    if len(clients) != 1:
        raise ValueError(f"expected exactly one {DASHBOARD} client")
    client = clients[0]
    # Exact address, no wildcard: the dashboard only ever uses this one.
    client["redirectUris"] = [f"{ORIGIN}/admin/"]
    client["webOrigins"] = [ORIGIN]
    # "+" means: the same addresses as redirectUris are allowed after logout.
    client["attributes"]["post.logout.redirect.uris"] = "+"
    text = json.dumps(out)
    if "localhost" in text or "127.0.0.1" in text:
        raise ValueError("a local address is left in the production realm")
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    source, target = Path(argv[0]), Path(argv[1])
    realm = render(json.loads(source.read_text(encoding="utf-8")))
    target.write_text(json.dumps(realm, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
