# shellcheck shell=bash
# Shared by the production scripts. Sourced, not run.
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT/.env.production}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/sales-agent}"

say() { echo "==> $*"; }
die() { echo "STOPPED: $*" >&2; exit 1; }
need() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null 2>&1 || die "'$tool' is not installed (see docs/deployment/lightsail.md)"
  done
}

# One value from the env file, without running the file as shell code.
env_value() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; }

compose() { bash "$ROOT/scripts/prod/compose.sh" "$@"; }

# Commands inside the database containers. The local socket needs no password.
app_pg() { compose exec -T postgres "$@"; }
kc_pg() { compose exec -T keycloak-db "$@"; }
app_sql() { app_pg psql -U "$APP_DB_USER" -d "$APP_DB" -v ON_ERROR_STOP=1 -Atqc "$1" </dev/null; }
kc_sql() { kc_pg psql -U keycloak -d keycloak -v ON_ERROR_STOP=1 -Atqc "$1" </dev/null; }

load_db_names() {
  [ -r "$ENV_FILE" ] || die "cannot read $ENV_FILE"
  APP_DB="$(env_value POSTGRES_DB)"; APP_DB="${APP_DB:-voice_sales_agent}"
  APP_DB_USER="$(env_value POSTGRES_USER)"; APP_DB_USER="${APP_DB_USER:-app_user}"
}

# Tables in the application schema: 0 means a fresh, empty database.
# shellcheck disable=SC2034  # used by the scripts that source this file
COUNT_TABLES="select count(*) from pg_tables where schemaname = 'public'"
