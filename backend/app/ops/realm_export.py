"""Realm ki settings JSON me stdout par. Backup script ise seedhe encrypt karti hai."""

import json
import sys

from app.ops.keycloak_admin import KeycloakAdmin, KeycloakAdminSettings, OpsError


def main() -> int:
    settings = KeycloakAdminSettings()  # pyright: ignore[reportCallIssue]
    try:
        realm = KeycloakAdmin(settings).export_realm()
    except OpsError as error:
        print(f"realm export failed: {error}", file=sys.stderr)
        return 1
    json.dump(realm, sys.stdout, indent=2, sort_keys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
