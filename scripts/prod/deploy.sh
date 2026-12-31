#!/usr/bin/env bash
# Install or update the production stack from the checked-out commit.
#   bash scripts/prod/deploy.sh
# Safe to run again. On an existing installation it makes a backup first.
# It never deletes data and never goes back to an older database version.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need docker python3 git

say "1/7 Checking the settings"
python3 "$ROOT/scripts/prod/check_env.py" "$ENV_FILE"
load_db_names

say "2/7 Building images (a few minutes the first time)"
# One after the other: parallel builds can use up the memory of a small server.
compose build api
compose build keycloak
compose build web

say "3/7 Starting the databases"
compose up -d --wait postgres redis keycloak-db

say "4/7 Backup before any change"
# Fail-closed (scripts/prod/lib.sh): stops the whole deployment if it cannot be sure
# whether the database holds data, so migrations never run without a needed backup.
pre_migration_backup

say "5/7 Database roles, passwords and migrations"
compose run --rm -T db-bootstrap
compose run --rm -T migrate

say "6/7 Starting the services"
compose up -d --wait --wait-timeout 300 keycloak
compose up -d --wait --wait-timeout 180 api maintenance-worker web

# Public ingress is Cloudflare Tunnel. Start it only when its token is set, so a
# server without the token (and CI) simply runs the stack with no public ingress.
if [ -n "$(env_value CLOUDFLARE_TUNNEL_TOKEN)" ]; then
  say "    Starting the Cloudflare tunnel"
  compose --profile tunnel up -d --wait --wait-timeout 120 cloudflared
else
  say "    CLOUDFLARE_TUNNEL_TOKEN not set: tunnel not started (no public ingress yet)"
fi

say "7/7 Status"
compose ps
echo
echo "Done. Next: check https://$(env_value PUBLIC_HOST)/api/health"
