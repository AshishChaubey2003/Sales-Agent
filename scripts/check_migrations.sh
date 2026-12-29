#!/usr/bin/env bash
# CI-only: migrations ko up -> down -> up chala kar schema ke security
# invariants check karta hai. Sirf throwaway database par chalao
# (downgrade audit_events aur roles hata deta hai).
set -euo pipefail

: "${POSTGRES_HOST:?}" "${POSTGRES_PASSWORD:?}" "${APP_OWNER_PASSWORD:?}"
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

# 0012 tak superuser chalata hai, uske baad app_owner (python -m app.database.migrate).
boot() { python -m alembic -x as=bootstrap "$@"; }

heads=$(python -m alembic heads | grep -c '(head)')
expect "exactly one alembic head" "$heads" "1"

boot upgrade 0011
boot downgrade base
boot upgrade 0011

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
boot downgrade 0008
q "insert into tenants (slug, name) values ('mig-check', 'x')" >/dev/null
q "insert into users (issuer, subject) values ('https://mig.invalid', 'u')" >/dev/null
boot upgrade 0011
expect "0009 seeds three system roles" \
  "$(q "select string_agg(name, ',' order by name) from roles where tenant_id is null")" "admin,agent,owner"
expect "0009 assigns no role to existing users" "$(q "select count(*) from memberships")" "0"
expect "0009 keeps existing users and tenants" \
  "$(q "select (select count(*) from users) || ',' || (select count(*) from tenants)")" "1,1"

q "insert into memberships (tenant_id, user_id, role_id) select t.id, u.id, r.id from tenants t, users u, roles r where r.tenant_id is null and r.name = 'owner'" >/dev/null
if boot downgrade 0008 >/dev/null 2>&1; then
  echo "FAIL: downgrade removed a system role that is in use" >&2; exit 1
fi
echo "ok: downgrade is refused while a system role is in use"
expect "refused downgrade changed nothing" \
  "$(q "select (select count(*) from roles) || ',' || (select count(*) from memberships)")" "3,1"
q "delete from memberships" >/dev/null

boot downgrade 0008
q "insert into roles (name) values ('agent')" >/dev/null
q "insert into role_permissions select r.id, p.id from roles r, permissions p where p.code = 'members.manage'" >/dev/null
if boot upgrade 0011 >/dev/null 2>&1; then
  echo "FAIL: 0009 accepted an agent role with extra permissions" >&2; exit 1
fi
echo "ok: 0009 refuses an existing role with extra permissions"
q "delete from role_permissions" >/dev/null
boot upgrade 0011
expect "0009 reuses an existing role with no extra permissions" \
  "$(q "select count(*) from roles where name = 'agent'")" "1"
q "delete from tenants" >/dev/null
q "delete from users" >/dev/null

# 0012: asli jaisa data, upgrade, rollback, dobara upgrade.
q "insert into tenants (slug, name) values ('own-a', 'A'), ('own-b', 'B')" >/dev/null
q "insert into tenant_settings (tenant_id) select id from tenants" >/dev/null
q "insert into users (issuer, subject) values ('https://mig.invalid', 'u1'), ('https://mig.invalid', 'u2')" >/dev/null
q "insert into memberships (tenant_id, user_id, role_id, status) select t.id, u.id, r.id, 'active' from tenants t join users u on right(u.subject, 1) = case t.slug when 'own-a' then '1' else '2' end, roles r where r.tenant_id is null and r.name = 'admin'" >/dev/null
q "insert into audit_events (tenant_id, actor_type, action, resource_type, outcome) select id, 'system', 'check', 'tenant', 'success' from tenants" >/dev/null
q "insert into security_events (target_tenant_id, permission) select id, 'check' from tenants" >/dev/null
q "create table persist_check (n int)" >/dev/null
q "insert into persist_check values (42)" >/dev/null

# Har table ki har row, aur sab kuch jo pg_dump jaanta hai (grants, RLS, policies,
# triggers, constraints, indexes, sequences). Sirf owner aur grantor alag honge.
rows() {
  for t in tenants tenant_settings users memberships roles role_permissions permissions audit_events security_events persist_check; do
    echo "$t $(q "select count(*), md5(string_agg(x::text, '|' order by x::text)) from $t x")"
  done
}
schema() {
  pg_dump -h "$POSTGRES_HOST" -p "${POSTGRES_PORT:-5432}" -U "$PGUSER_OWNER" \
    -d "$PGDB" --schema-only | grep -v '^--' | grep -v '^\\' | grep .
}
acl() { q "select relname, relowner::regrole, relacl from pg_class where relnamespace = 'public'::regnamespace order by 1"; }

# Extension db-bootstrap ka kaam hai, 0012 ka nahi (0015 ise maangti hai). Pehle
# se laga do, taaki neeche ka farak sirf 0012 ka ho.
q "create extension if not exists btree_gist" >/dev/null

work="$(mktemp -d)"
rows > "$work/rows.before"; schema > "$work/schema.before"; acl > "$work/acl.before"

python -m app.database.provision
rows > "$work/rows.after"; schema > "$work/schema.after"
expect "0012 keeps every row" "$(diff "$work/rows.before" "$work/rows.after")" ""
changed="$(diff "$work/schema.before" "$work/schema.after" | grep '^[<>]' \
  | grep -vE 'OWNER TO (app_user|app_owner);$' || true)"
expect "0012 changes only owners, schema rights and default function rights" "$changed" \
  "> GRANT ALL ON SCHEMA public TO app_owner;
> ALTER DEFAULT PRIVILEGES FOR ROLE app_owner REVOKE ALL ON FUNCTIONS FROM PUBLIC;"
expect "0012 moves 10 tables, 2 sequences, 20 indexes" \
  "$(q "select string_agg(format('%s:%s', relkind, n), ' ' order by relkind::text) from (select relkind, count(*) n from pg_class where relowner = 'app_owner'::regrole and relkind in ('r', 'S', 'i') and relnamespace = 'public'::regnamespace group by 1) x")" \
  "S:2 i:20 r:10"
expect "0012 moves 4 functions" \
  "$(q "select count(*) from pg_proc where proowner = 'app_owner'::regrole")" "4"
expect "0012 moves TOAST tables too" \
  "$(q "select count(*) from pg_class c join pg_class t on t.oid = c.reltoastrelid where c.relowner = 'app_owner'::regrole and t.relowner <> c.relowner")" "0"
expect "an unknown table keeps its owner" \
  "$(q "select relowner::regrole from pg_class where relname = 'persist_check'")" "app_user"
expect "fingerprint file matches migration 0012" \
  "$(python -m app.database.fingerprint | diff - app/database/fingerprint_0012.txt)" ""

# Rakha hua trigger: rollback mana ho aur trigger ka code kabhi na chale.
own() { PGPASSWORD="$APP_OWNER_PASSWORD" psql -h "$POSTGRES_HOST" -p "${POSTGRES_PORT:-5432}" -U app_owner -d "$PGDB" -qAtc "$1"; }
own "create function planted() returns trigger language plpgsql as \$\$ begin alter role app_runtime superuser; return new; end \$\$"
own "create trigger planted before update on alembic_version for each row execute function planted()"
if python -m app.database.provision --rollback-owner 2>"$work/refused"; then
  echo "FAIL: rollback ran with planted code in the database" >&2; exit 1
fi
expect "rollback names the planted trigger" \
  "$(grep -c 'unexpected: trigger | public.alembic_version.planted' "$work/refused")" "1"
expect "planted code never ran" "$(q "select rolsuper from pg_roles where rolname = 'app_runtime'")" "f"
expect "app_owner can log in again after the refused rollback" "$(own "select 1")" "1"
own "drop trigger planted on alembic_version"
own "drop function planted()"

python -m app.database.provision --rollback-owner
rows > "$work/rows.back"; schema > "$work/schema.back"; acl > "$work/acl.back"
expect "rollback keeps every row" "$(diff "$work/rows.before" "$work/rows.back")" ""
expect "rollback restores the schema exactly" "$(diff "$work/schema.before" "$work/schema.back")" ""
expect "rollback restores owners and grants exactly" "$(diff "$work/acl.before" "$work/acl.back")" ""
expect "rollback removes both roles" \
  "$(q "select count(*) from pg_roles where rolname in ('app_owner', 'app_maintenance')")" "0"

python -m app.database.provision
schema > "$work/schema.again"
expect "upgrading again gives the same result" "$(diff "$work/schema.after" "$work/schema.again")" ""

# Backup aur restore, alag database me.
pg_dump -h "$POSTGRES_HOST" -p "${POSTGRES_PORT:-5432}" -U "$PGUSER_OWNER" -d "$PGDB" -Fc -f "$work/backup.dump"
q "create database restore_check" >/dev/null
# CI machine ka pg_restore naye version ka ho sakta hai aur PostgreSQL 16 ko anjaan
# `transaction_timeout` bhejta hai. Sirf wahi line hatate hain; baaki har error par ruko.
pg_restore -f - "$work/backup.dump" | grep -v '^SET transaction_timeout' \
  | psql -h "$POSTGRES_HOST" -p "${POSTGRES_PORT:-5432}" -U "$PGUSER_OWNER" -d restore_check -q -v ON_ERROR_STOP=1 >/dev/null
PGDB=restore_check; rows > "$work/rows.restored"; schema > "$work/schema.restored"; PGDB="${POSTGRES_DB:-voice_sales_agent}"
expect "restored backup has every row" "$(diff "$work/rows.after" "$work/rows.restored")" ""
expect "restored backup has the same schema, owners and grants" \
  "$(diff "$work/schema.after" "$work/schema.restored")" ""
q "drop database restore_check" >/dev/null
if PGPASSWORD="$APP_OWNER_PASSWORD" pg_dump -h "$POSTGRES_HOST" -p "${POSTGRES_PORT:-5432}" -U app_owner -d "$PGDB" -T persist_check -f /dev/null 2>/dev/null; then
  echo "FAIL: app_owner made a backup although RLS hides rows" >&2; exit 1
fi
echo "ok: a backup as app_owner is refused instead of being incomplete"

# 0013 aur aage: app_owner chalata hai, aur har migration theek 0012 par laut sake.
q "delete from tenant_settings where tenant_id = (select id from tenants where slug = 'own-a')" >/dev/null
python -m app.database.migrate
expect "0013 gives every tenant exactly one settings row" \
  "$(q "select (select count(*) from tenants) || ',' || (select count(*) from tenant_settings)")" "2,2"
# 0014: app_maintenance sirf trigger ke raaste DELETE kar sakta hai, aur kuch nahi.
expect "0014: app_maintenance has DELETE and INSERT on audit_events, no UPDATE or TRUNCATE" \
  "$(q "select has_table_privilege('app_maintenance','audit_events','DELETE')::text || ',' || has_any_column_privilege('app_maintenance','audit_events','INSERT')::text || ',' || has_table_privilege('app_maintenance','audit_events','UPDATE,TRUNCATE')::text")" \
  "true,true,false"
expect "0014: app_maintenance owns nothing and has no memberships" \
  "$(q "select (select count(*) from pg_shdepend where refobjid = 'app_maintenance'::regrole and deptype = 'o') || ',' || (select count(*) from pg_auth_members where 'app_maintenance'::regrole in (member, roleid))")" "0,0"
expect "0014: nobody else gained rights on audit_events" \
  "$(q "select string_agg(grantee::regrole::text || ':' || privilege_type, ' ' order by 1) from pg_class c, aclexplode(c.relacl) a where c.relname = 'audit_events' and a.grantee <> 'app_owner'::regrole and a.privilege_type <> 'INSERT'")" \
  "app_maintenance:DELETE"
if q "set app.audit_purge = on; delete from audit_events" >/dev/null 2>&1; then
  echo "FAIL: superuser deleted audit rows" >&2; exit 1
fi
echo "ok: 0014: the superuser still cannot delete audit rows"
# 0015: har tenant table alag-thalag, aur business tables par app_runtime ko DELETE nahi.
expect "0015: every table with tenant_id has forced RLS and a policy" \
  "$(q "select count(*) from pg_class c join pg_attribute a on a.attrelid = c.oid where c.relkind = 'r' and c.relnamespace = 'public'::regnamespace and a.attname = 'tenant_id' and not a.attisdropped and not (c.relrowsecurity and c.relforcerowsecurity and exists (select 1 from pg_policy p where p.polrelid = c.oid))")" "0"
expect "0015: app_runtime cannot delete or truncate business data" \
  "$(q "select bool_or(has_table_privilege('app_runtime', t, 'DELETE,TRUNCATE')) from unnest(array['business_profiles','products','services','product_prices','business_hours']) t")" "f"
expect "0015: system roles hold the approved business permissions" \
  "$(q "select string_agg(r.name || ':' || p.code, ' ' order by r.name, p.code) from roles r join role_permissions rp on rp.role_id = r.id join permissions p on p.id = rp.permission_id where r.tenant_id is null and (p.code like 'business%' or p.code = 'catalog.manage')")" \
  "admin:business.read admin:business_hours.manage admin:business_profile.manage admin:catalog.manage agent:business.read owner:business.read owner:business_hours.manage owner:business_profile.manage owner:catalog.manage"
python -m alembic downgrade 0012
expect "after going back the database code equals 0012" \
  "$(python -m app.database.fingerprint | diff - app/database/fingerprint_0012.txt)" ""
expect "after going back app_maintenance has no rights left" \
  "$(q "select count(*) from pg_shdepend where refobjid = 'app_maintenance'::regrole")" "0"
python -m app.database.migrate

# Agle tests ke liye khaali database.
q "delete from tenants" >/dev/null
q "delete from users" >/dev/null
q "drop table persist_check" >/dev/null
rm -rf "$work"
echo "migration checks passed"
