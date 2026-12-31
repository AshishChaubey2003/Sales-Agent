#!/usr/bin/env bash
# Unit tests for the fail-closed pre-migration backup decision (scripts/prod/lib.sh).
# No Docker and no database: the one call that reaches the database (app_pg) and the
# one that makes the backup (run_backup) are stubbed, so every branch is exercised
# deterministically. Run it anywhere: bash scripts/prod/test_deploy_backup.sh
set -uo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIB="$ROOT_DIR/scripts/prod/lib.sh"
fails=0

# Run pre_migration_backup once in an isolated subshell with a stubbed database and
# backup, then report its combined output and exit code.
#   db_out   what the database query prints
#   db_rc    the query's exit code (non-zero = connection or SQL failure)
#   skip     value of SKIP_BACKUP ("" or "1")
#   bk_rc    exit code the backup would return if it runs
attempt() {
  local db_out="$1" db_rc="$2" skip="$3" bk_rc="$4"
  (
    # lib.sh turns on `set -euo pipefail`; die() calls exit, which ends this subshell.
    ENV_FILE=/dev/null
    # shellcheck source=scripts/prod/lib.sh
    source "$LIB"
    APP_DB=test_db APP_DB_USER=test_user
    SKIP_BACKUP="$skip"
    _DB_OUT="$db_out" _DB_RC="$db_rc" _BK_RC="$bk_rc"
    # Stub the only two side effects. app_sql calls app_pg with psql arguments that
    # the stub ignores; the stub reproduces a real query's stdout and exit code.
    app_pg() { printf '%s' "$_DB_OUT"; return "$_DB_RC"; }
    run_backup() { echo "BACKUP_RAN"; return "$_BK_RC"; }
    pre_migration_backup && echo "REACHED_MIGRATIONS"
  ) 2>&1
}

# check NAME  db_out db_rc skip bk_rc  want_rc  must_contain...  !must_not_contain...
check() {
  local name="$1" db_out="$2" db_rc="$3" skip="$4" bk_rc="$5" want_rc="$6"
  shift 6
  local out rc ok=1 token
  out="$(attempt "$db_out" "$db_rc" "$skip" "$bk_rc")"
  rc=$?
  [ "$rc" = "$want_rc" ] || { ok=0; echo "  exit $rc, wanted $want_rc"; }
  for token in "$@"; do
    if [ "${token:0:1}" = "!" ]; then
      case "$out" in *"${token:1}"*) ok=0; echo "  should not contain: ${token:1}";; esac
    else
      case "$out" in *"$token"*) ;; *) ok=0; echo "  missing: $token";; esac
    fi
  done
  if [ "$ok" = 1 ]; then
    echo "ok: $name"
  else
    echo "FAIL: $name"; echo "    | ${out//$'\n'/$'\n    | '}"; fails=$((fails + 1))
  fi
}

# 1. Brand new / empty database: proceed, no backup.
check "empty database -> first install, no backup" \
  none 0 "" 0  0  REACHED_MIGRATIONS "first install" "!BACKUP_RAN" "!STOPPED"

# 2. Database with tenants: back up, then proceed.
check "populated database -> backup then migrate" \
  data 0 "" 0  0  REACHED_MIGRATIONS BACKUP_RAN "backing up before any migration" "!STOPPED"

# 3. Populated database with SKIP_BACKUP=1 (restore flow): proceed without a backup.
check "populated + SKIP_BACKUP=1 -> skip backup, proceed" \
  data 0 1 0  0  REACHED_MIGRATIONS "SKIP_BACKUP=1" "!BACKUP_RAN"

# 4. Backup command fails: stop before migrations.
check "backup failure -> stop, no migrations" \
  data 0 "" 1  1  STOPPED BACKUP_RAN "the backup failed" "!REACHED_MIGRATIONS"

# 5. Transient connection failure (psql exit 2, empty output): stop.
check "transient connection failure -> stop" \
  "" 2 "" 0  1  STOPPED "could not ask the database" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 6. SQL query failure (ON_ERROR_STOP, psql exit 3): stop.
check "sql query failure -> stop" \
  "" 3 "" 0  1  STOPPED "could not ask the database" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 7. Query succeeds but prints an unexpected value: stop (never assume empty).
check "invalid query output -> stop" \
  surprise 0 "" 0  1  STOPPED "unexpected answer" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 8. Query succeeds but prints nothing: stop (never assume empty).
check "empty output with success code -> stop" \
  "" 0 "" 0  1  STOPPED "unexpected answer" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

echo
if [ "$fails" = 0 ]; then
  echo "all backup-decision tests passed"
else
  echo "$fails backup-decision test(s) FAILED" >&2
  exit 1
fi
