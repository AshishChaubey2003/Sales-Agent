#!/usr/bin/env bash
# Open the Keycloak admin console for a short time, reachable only through SSH.
#   bash scripts/prod/keycloak_console.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need docker
[ -r "$ENV_FILE" ] || die "cannot read $ENV_FILE"
closing=""
close() {
  [ -z "$closing" ] || return 0
  closing=1
  say "Closing the console"
  compose --profile console rm -sf keycloak-console >/dev/null
  # Each Keycloak keeps its own copy of the settings in memory; a restart makes the
  # normal one read your changes. Logins are down for about a minute.
  say "Restarting Keycloak so that it sees your changes"
  compose restart keycloak
  compose up -d --wait --wait-timeout 240 keycloak
}
trap close EXIT
trap 'exit 1' INT TERM
say "Starting the console (about a minute)"
compose --profile console up -d --wait --wait-timeout 240 keycloak-console
cat <<'TEXT'

On your own PC, in a NEW PowerShell window, open the tunnel and keep it open:

    ssh -N -L 8081:172.30.10.31:8080 YOUR-SERVER

Then open   http://localhost:8081/kc/admin/   in the browser.
User: KEYCLOAK_ADMIN_USER, password: KEYCLOAK_ADMIN_PASSWORD from the production env file.
TEXT
if [ "${CONSOLE_NO_WAIT:-}" = 1 ]; then exit 0; fi
read -r -p "Press Enter here when you are finished. " _
