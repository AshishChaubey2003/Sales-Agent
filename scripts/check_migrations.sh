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

expect "app_platform is NOSUPERUSER/NOBYPASSRLS" \
  "$(q "select rolsuper::text||','||rolbypassrls::text from pg_roles where rolname='app_platform'")" \
  "false,false"
expect "runtime cannot create tenants" \
  "$(q "select has_any_column_privilege('app_runtime','tenants','INSERT,UPDATE')")" "f"

for t in tenants tenant_settings roles memberships role_permissions security_events; do
  expect "$t has forced RLS" \
    "$(q "select relrowsecurity::text||','||relforcerowsecurity::text from pg_class where relname='$t'")" \
    "true,true"
done

for role in app_runtime app_platform; do
  expect "$role cannot read or change security_events" \
    "$(q "select has_any_column_privilege('$role','security_events','SELECT,UPDATE') or has_table_privilege('$role','security_events','DELETE,TRUNCATE')")" "f"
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
# 0009: purane data par roles seed karna, aur rollback.
python -m alembic downgrade 0008
q "insert into tenants (slug, name) values ('mig-check', 'x')" >/dev/null
q "insert into users (issuer, subject) values ('https://mig.invalid', 'u')" >/dev/null
python -m alembic upgrade head
expect "0009 seeds three system roles" \
  "$(q "select string_agg(name, ',' order by name) from roles where tenant_id is null")" "admin,agent,owner"
expect "0009 assigns no role to existing users" "$(q "select count(*) from memberships")" "0"
expect "0009 keeps existing users and tenants" \
  "$(q "select (select count(*) from users) || ',' || (select count(*) from tenants)")" "1,1"

q "insert into memberships (tenant_id, user_id, role_id) select t.id, u.id, r.id from tenants t, users u, roles r where r.tenant_id is null and r.name = 'owner'" >/dev/null
if python -m alembic downgrade 0008 >/dev/null 2>&1; then
  echo "FAIL: downgrade removed a system role that is in use" >&2; exit 1
fi
echo "ok: downgrade is refused while a system role is in use"
expect "refused downgrade changed nothing" \
  "$(q "select (select count(*) from roles) || ',' || (select count(*) from memberships)")" "3,1"
q "delete from memberships" >/dev/null

python -m alembic downgrade 0008
q "insert into roles (name) values ('agent')" >/dev/null
q "insert into role_permissions select r.id, p.id from roles r, permissions p where p.code = 'members.manage'" >/dev/null
if python -m alembic upgrade head >/dev/null 2>&1; then
  echo "FAIL: 0009 accepted an agent role with extra permissions" >&2; exit 1
fi
echo "ok: 0009 refuses an existing role with extra permissions"
q "delete from role_permissions" >/dev/null
python -m alembic upgrade head
expect "0009 reuses an existing role with no extra permissions" \
  "$(q "select count(*) from roles where name = 'agent'")" "1"
q "delete from tenants" >/dev/null
q "delete from users" >/dev/null
echo "migration checks passed"
