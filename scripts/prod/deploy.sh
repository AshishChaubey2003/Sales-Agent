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

companies=0
if [ "$(app_sql "$COUNT_TABLES")" != 0 ]; then
  # Fails on a half-finished first installation without this table: then there is no data.
  companies="$(app_sql 'select count(*) from tenants' 2>/dev/null || echo 0)"
fi
if [ "$companies" = 0 ]; then
  say "4/7 No company exists yet: nothing to back up"
elif [ "${SKIP_BACKUP:-}" = 1 ]; then
  say "4/7 Existing data found. Backup SKIPPED because SKIP_BACKUP=1"
else
  say "4/7 Existing data found: backup first"
  bash "$ROOT/scripts/prod/backup.sh" || die "the backup failed, so nothing was updated"
fi

say "5/7 Database roles, passwords and migrations"
compose run --rm -T db-bootstrap
compose run --rm -T migrate

say "6/7 Starting the services"
compose up -d --wait --wait-timeout 300 keycloak
compose up -d --wait --wait-timeout 180 api maintenance-worker web

say "7/7 Status"
compose ps
echo
echo "Done. Next: check https://$(env_value PUBLIC_HOST)/api/health"
