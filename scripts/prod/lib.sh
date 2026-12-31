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

# One healthy connection always answers exactly 'data' or 'none':
#   data = the tenants table exists AND holds at least one row (real data to lose)
#   none = no tenants table yet, or it exists but is empty (zero tenants)
# to_regclass returns NULL instead of erroring when the table is absent, so a brand
# new database answers 'none' cleanly. Any other outcome (error, empty, surprise
# value) is treated as "unknown" by pre_migration_backup, which then stops.
# shellcheck disable=SC2034  # used by the scripts that source this file
BACKUP_STATE_SQL="select case
  when to_regclass('public.tenants') is null then 'none'
  when exists (select 1 from tenants) then 'data'
  else 'none' end"

# Indirection so the unit test (scripts/prod/test_deploy_backup.sh) can stub it.
run_backup() { bash "$ROOT/scripts/prod/backup.sh"; }

# Fail-closed: make a backup before migrations whenever the database may hold data.
# It runs the backup only when a query positively confirms existing tenant data; it
# permits the first-install path only when a query positively confirms none; and it
# STOPS on any database error, empty answer, or unexpected value, so a transient
# fault can never be mistaken for an empty database and skip the backup.
pre_migration_backup() {
  local state
  # Split declaration from assignment: a `local x=$(...)` would mask the exit code.
  state="$(app_sql "$BACKUP_STATE_SQL")" \
    || die "could not ask the database whether it holds data; nothing was changed"
  case "$state" in
    data)
      if [ "${SKIP_BACKUP:-}" = 1 ]; then
        say "    Existing tenant data found. Backup SKIPPED because SKIP_BACKUP=1 (restore flow)"
      else
        say "    Existing tenant data found: backing up before any migration"
        run_backup || die "the backup failed, so nothing was changed"
      fi
      ;;
    none)
      say "    No tenant data yet: first install, nothing to back up"
      ;;
    *)
      die "the database gave an unexpected answer about its contents; refusing to continue. Nothing was changed"
      ;;
  esac
}
