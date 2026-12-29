#!/usr/bin/env bash
# CI-only: migrations ko up -> down -> up chala kar schema ke security
# invariants check karta hai. Sirf throwaway database par chalao
# (downgrade audit_events aur roles hata deta hai).
set -euo pipefail

: "${POSTGRES_HOST:?}" "${POSTGRES_PASSWORD:?}"
PGUSER_OWNER="${POSTGRES_USER:-app_user}"
PGDB="${POSTGRES_DB:-voice_sales_agent}"
export PGPASSWORD="$POSTGRES_PASSWORD"

q() {
  psql -h "$POSTGRES_HOST" -p "${POSTGRES_PORT:-5432}" -U "$PGUSER_OWNER" \
    -d "$PGDB" -Atc "$1"
}

expect() { # expect <description> <actual> <expected>
  if [ "$2" != "$3" ]; then
    echo "FAIL: $1 (got '$2', want '$3')" >&2
    exit 1
  fi
  echo "ok: $1"
}

heads=$(python -m alembic heads | grep -c '(head)')
expect "exactly one alembic head" "$heads" "1"

python -m alembic upgrade head
python -m alembic downgrade base
python -m alembic upgrade head

expect "app_runtime is NOSUPERUSER/NOBYPASSRLS" \
  "$(q "select rolsuper::text||','||rolbypassrls::text from pg_roles where rolname='app_runtime'")" \
  "false,false"

for t in tenants tenant_settings roles memberships role_permissions; do
  expect "$t has forced RLS" \
    "$(q "select relrowsecurity::text||','||relforcerowsecurity::text from pg_class where relname='$t'")" \
    "true,true"
done

expect "runtime cannot UPDATE audit_events" \
  "$(q "select has_table_privilege('app_runtime','audit_events','UPDATE')::text")" "false"
expect "runtime cannot DELETE audit_events" \
  "$(q "select has_table_privilege('app_runtime','audit_events','DELETE')::text")" "false"
expect "runtime can INSERT audit_events" \
  "$(q "select has_table_privilege('app_runtime','audit_events','INSERT')::text")" "true"
for t in roles role_permissions permissions memberships users; do
  expect "runtime cannot write $t" \
    "$(q "select has_any_column_privilege('app_runtime','$t','INSERT,UPDATE') or has_table_privilege('app_runtime','$t','DELETE,TRUNCATE')")" "f"
done
expect "runtime cannot read users email columns" \
  "$(q "select has_column_privilege('app_runtime','users','email_ciphertext','SELECT') or has_column_privilege('app_runtime','users','email_blind_index','SELECT')")" "f"
echo "migration checks passed"
