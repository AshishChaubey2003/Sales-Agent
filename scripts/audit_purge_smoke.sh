#!/usr/bin/env bash
# CI-only: audit purge asli Compose stack par. Purani rows nahi hoti (stack abhi
# bana hai), isliye yahan dekhte hain: dry run aur apply chalte hain, kuch nahi
# jata, koi record nahi banta; app_maintenance ke haq bas utne hain; aur bina
# password ke service saaf error ke saath rukti hai.
set -euo pipefail
: "${APP_MAINTENANCE_PASSWORD:?}"

expect() {
  if [ "$2" != "$3" ]; then echo "FAIL: $1 (got '$2', want '$3')" >&2; exit 1; fi
  echo "ok: $1"
}
q() { docker compose exec -T postgres psql -U app_user -d voice_sales_agent -Atc "$1"; }
run() { docker compose --profile maintenance run --rm audit-purge "$@"; }

before="$(q "select count(*) from audit_events")"
expect "migration 0014 or later is applied" "$(q "select version_num >= '0014' from alembic_version")" "t"
expect "app_maintenance can log in, without BYPASSRLS" \
  "$(q "select rolcanlogin::text || ',' || rolsuper::text || ',' || rolbypassrls::text from pg_roles where rolname = 'app_maintenance'")" \
  "true,false,false"
expect "app_maintenance owns nothing" \
  "$(q "select count(*) from pg_shdepend where refobjid = 'app_maintenance'::regrole and deptype = 'o'")" "0"
expect "app_maintenance has DELETE on audit_events and no UPDATE or TRUNCATE" \
  "$(q "select has_table_privilege('app_maintenance','audit_events','DELETE')::text || ',' || has_table_privilege('app_maintenance','audit_events','UPDATE,TRUNCATE')::text")" \
  "true,false"
expect "app_maintenance cannot touch security_events or users" \
  "$(q "select has_any_column_privilege('app_maintenance','security_events','SELECT,INSERT,UPDATE') or has_table_privilege('app_maintenance','security_events','DELETE,TRUNCATE') or has_any_column_privilege('app_maintenance','users','SELECT')")" "f"

out="$(run)"
echo "$out" | grep -q "rows expired (dry run, nothing deleted)" || { echo "FAIL: dry run output: $out" >&2; exit 1; }
echo "ok: dry run"
out="$(run python -m app.database.purge_audit --apply)"
echo "$out" | grep -q " 0 rows deleted" || { echo "FAIL: apply output: $out" >&2; exit 1; }
echo "ok: apply with no expired rows"
expect "nothing was deleted and no record was written" "$(q "select count(*) from audit_events")" "$before"
expect "no purge record exists" "$(q "select count(*) from audit_events where action = 'audit_events.purge'")" "0"

if APP_MAINTENANCE_PASSWORD="" run >/dev/null 2>err.txt; then
  echo "FAIL: purge ran without a maintenance password" >&2; exit 1
fi
grep -q "APP_MAINTENANCE_PASSWORD is not set" err.txt
echo "ok: no password, clear error, nothing runs"
echo "audit purge smoke test passed"
