#!/usr/bin/env bash
# Unit tests for the fail-closed pre-migration backup decision (scripts/prod/lib.sh).
# No Docker and no database: the one call that reaches the database (app_pg) and the
# one that makes the backup (run_backup) are stubbed, so every branch is exercised
# deterministically. Run it anywhere: bash scripts/prod/test_deploy_backup.sh
#
# The decision uses TWO queries (see lib.sh): first "does the tenants table exist?"
# (to_regclass), then, only if it does, "does it hold any row?" (exists). The stub
# dispatches on the SQL text so each query can be driven independently. This is what
# the real first-install path needs: the table-exists query must answer cleanly when
# the table is absent, instead of the whole statement failing to parse.
set -uo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIB="$ROOT_DIR/scripts/prod/lib.sh"
fails=0

# Run pre_migration_backup once in an isolated subshell with a stubbed database and
# backup, then report its combined output and exit code.
#   tbl_out  what the "does the tenants table exist?" query prints (t/f/other)
#   tbl_rc   that query's exit code (non-zero = connection or SQL failure)
#   dat_out  what the "does it hold any row?" query prints (t/f/other)
#   dat_rc   that query's exit code
#   skip     value of SKIP_BACKUP ("" or "1")
#   bk_rc    exit code the backup would return if it runs
attempt() {
  local tbl_out="$1" tbl_rc="$2" dat_out="$3" dat_rc="$4" skip="$5" bk_rc="$6"
  (
    # lib.sh turns on `set -euo pipefail`; die() calls exit, which ends this subshell.
    ENV_FILE=/dev/null
    # shellcheck source=scripts/prod/lib.sh
    source "$LIB"
    APP_DB=test_db APP_DB_USER=test_user
    SKIP_BACKUP="$skip"
    _TBL_OUT="$tbl_out" _TBL_RC="$tbl_rc" _DAT_OUT="$dat_out" _DAT_RC="$dat_rc" _BK_RC="$bk_rc"
    # Stub the only two side effects. app_sql calls app_pg with psql arguments whose
    # last element is the SQL; dispatch on it so the two queries answer independently.
    app_pg() {
      local args=( "$@" ) sql
      sql="${args[-1]}"
      case "$sql" in
        *to_regclass*) printf '%s' "$_TBL_OUT"; return "$_TBL_RC" ;;
        *)             printf '%s' "$_DAT_OUT"; return "$_DAT_RC" ;;
      esac
    }
    run_backup() { echo "BACKUP_RAN"; return "$_BK_RC"; }
    pre_migration_backup && echo "REACHED_MIGRATIONS"
  ) 2>&1
}

# check NAME  tbl_out tbl_rc dat_out dat_rc skip bk_rc  want_rc  must_contain...  !must_not_contain...
check() {
  local name="$1" tbl_out="$2" tbl_rc="$3" dat_out="$4" dat_rc="$5" skip="$6" bk_rc="$7" want_rc="$8"
  shift 8
  local out rc ok=1 token
  out="$(attempt "$tbl_out" "$tbl_rc" "$dat_out" "$dat_rc" "$skip" "$bk_rc")"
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

# 1. Brand new database, tenants table absent (THE first-install path that the old
#    single-statement query failed to parse): proceed, no backup, never run the data query.
check "no tenants table -> first install, no backup" \
  f 0 "" 0 "" 0  0  REACHED_MIGRATIONS "No tenants table yet" "!BACKUP_RAN" "!STOPPED"

# 2. Table exists but is empty (zero tenants): proceed, no backup.
check "empty tenants table -> first install, no backup" \
  t 0 f 0 "" 0  0  REACHED_MIGRATIONS "No tenant data yet" "!BACKUP_RAN" "!STOPPED"

# 3. Table exists with data: back up, then proceed.
check "populated database -> backup then migrate" \
  t 0 t 0 "" 0  0  REACHED_MIGRATIONS BACKUP_RAN "backing up before any migration" "!STOPPED"

# 4. Populated database with SKIP_BACKUP=1 (restore flow): proceed without a backup.
check "populated + SKIP_BACKUP=1 -> skip backup, proceed" \
  t 0 t 0 1 0  0  REACHED_MIGRATIONS "SKIP_BACKUP=1" "!BACKUP_RAN"

# 5. Backup command fails: stop before migrations.
check "backup failure -> stop, no migrations" \
  t 0 t 0 "" 1  1  STOPPED BACKUP_RAN "the backup failed" "!REACHED_MIGRATIONS"

# 6. Table-exists query: transient connection failure (psql exit 2): stop.
check "table check connection failure -> stop" \
  "" 2 "" 0 "" 0  1  STOPPED "whether the tenants table exists" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 7. Table-exists query: SQL failure (ON_ERROR_STOP, psql exit 3): stop.
check "table check sql failure -> stop" \
  "" 3 "" 0 "" 0  1  STOPPED "whether the tenants table exists" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 8. Table-exists query: unexpected value: stop (never assume).
check "table check invalid output -> stop" \
  maybe 0 "" 0 "" 0  1  STOPPED "unexpected answer about the tenants table" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 9. Table-exists query: empty output with success code: stop (never assume).
check "table check empty output -> stop" \
  "" 0 "" 0 "" 0  1  STOPPED "unexpected answer about the tenants table" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 10. Data query: transient connection failure after the table was confirmed: stop.
check "data check connection failure -> stop" \
  t 0 "" 2 "" 0  1  STOPPED "whether it holds data" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 11. Data query: unexpected value: stop (never assume empty).
check "data check invalid output -> stop" \
  t 0 surprise 0 "" 0  1  STOPPED "unexpected answer about its contents" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

# 12. Data query: empty output with success code: stop (never assume empty).
check "data check empty output -> stop" \
  t 0 "" 0 "" 0  1  STOPPED "unexpected answer about its contents" "!REACHED_MIGRATIONS" "!BACKUP_RAN"

echo
if [ "$fails" = 0 ]; then
  echo "all backup-decision tests passed"
else
  echo "$fails backup-decision test(s) FAILED" >&2
  exit 1
fi
