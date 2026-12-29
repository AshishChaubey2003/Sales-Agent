#!/usr/bin/env bash
# CI-only: asli Compose stack (postgres:16-alpine) par backup, restore aur 0012 ka
# rollback. Throwaway database hi: apne PC par mat chalao.
set -euo pipefail
: "${CI:?only for CI}" "${PLATFORM_ADMIN_TOKEN:?}"
BASE="http://127.0.0.1:${API_HOST_PORT:-8001}"
DB=voice_sales_agent

pg() { docker compose exec -T postgres "$@"; }
q() { pg psql -U app_user -d "$1" -Atc "$2"; }
expect() {
  if [ "$2" != "$3" ]; then echo "FAIL: $1 (got '$2', want '$3')" >&2; exit 1; fi
  echo "ok: $1"
}
boot() { docker compose --profile bootstrap run --rm db-bootstrap "$@"; }
dump() { pg pg_dump -U app_user -d "$1" --inserts | grep -v '^--' | grep -v '^\\' | grep .; }
owners() { q "$DB" "select string_agg(distinct tableowner::text, ',') from pg_tables where schemaname = 'public'"; }
api() { curl -s -o /dev/null -w '%{http_code}' -H "X-Admin-Token: $PLATFORM_ADMIN_TOKEN" "$BASE$1"; }

expect "server is PostgreSQL 16 on Alpine" \
  "$(q "$DB" "select version() like 'PostgreSQL 16.%' and version() like '%musl%'")" "t"
expect "all tables belong to app_owner" "$(owners)" "app_owner"

pg pg_dump -U app_user -d "$DB" -Fc -f /tmp/backup.dump
q postgres "create database restore_check" >/dev/null
pg pg_restore -U app_user -d restore_check --exit-on-error /tmp/backup.dump
expect "restored backup is identical, rows and rights" "$(diff <(dump "$DB") <(dump restore_check))" ""
q postgres "drop database restore_check" >/dev/null

rows() { dump "$DB" | grep '^INSERT' | sort | grep -v alembic_version; }
not_permissions() { grep -vE 'INSERT INTO public\.(permissions|role_permissions) '; }
latest="$(rows)"
# Baad ki migrations pehle wapas, app_owner ke saath. 0012 se head tak sirf 0015
# aur 0016 permissions/roles jod'te hain: 0015 = 4 permissions, 9 role rows
# (owner 4, admin 4, agent 1); 0016 = 5 permissions, 13 role rows (owner 5,
# admin 5, agent 3). Kul delta isliye 9:22, aur kuch nahi.
docker compose --profile migrate run --rm migrate alembic downgrade 0012
at_0012="$(rows)"
expect "going back to 0012 keeps every row outside the permission tables" \
  "$(diff <(echo "$latest" | not_permissions) <(echo "$at_0012" | not_permissions))" ""
expect "going back to 0012 removes exactly the 0015 and 0016 permissions and role rows" \
  "$(( $(echo "$latest" | grep -c 'INSERT INTO public\.permissions ') - $(echo "$at_0012" | grep -c 'INSERT INTO public\.permissions ') )):$(( $(echo "$latest" | grep -c 'INSERT INTO public\.role_permissions ') - $(echo "$at_0012" | grep -c 'INSERT INTO public\.role_permissions ') ))" \
  "9:22"
boot python -m app.database.provision --rollback-owner
expect "after the rollback all tables belong to app_user" "$(owners)" "app_user"
expect "rollback keeps every row" "$(rows)" "$at_0012"
expect "API works after the rollback" "$(api /health/db)$(api /tenants/none)" "200404"

boot
docker compose --profile migrate run --rm migrate
expect "all tables belong to app_owner again" "$(owners)" "app_owner"
expect "API works after upgrading again" "$(api /health/db)$(api /tenants/none)" "200404"
