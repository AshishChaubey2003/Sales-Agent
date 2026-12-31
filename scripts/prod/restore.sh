#!/usr/bin/env bash
# Check, rehearse or restore a backup made by backup.sh.
#
#   restore.sh check BACKUP.tar --identity KEY.txt   is the file complete and readable?
#   restore.sh drill BACKUP.tar --identity KEY.txt   full rehearsal in a throwaway
#                                                    database; production is not touched
#   restore.sh apply BACKUP.tar --identity KEY.txt   restore into a NEW, EMPTY server
#
# `apply` refuses if either production database already holds a table. There is no
# option to overwrite: a live database is never replaced by this script.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
usage() { sed -n '4,7p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }

[ $# -eq 4 ] && [ "$3" = --identity ] || usage
mode="$1" file="$2" identity="$4"
case "$mode" in check | drill | apply) ;; *) usage ;; esac
need docker age sha256sum tar python3
[ -r "$file" ] || die "cannot read $file"
[ -r "$identity" ] || die "cannot read the private key file"

work="$(mktemp -d)"
drill=""
cleanup() {
  if [ -n "$drill" ]; then docker rm -f "$drill" >/dev/null 2>&1 || true; fi
  rm -rf -- "${work:?}"
}
trap cleanup EXIT

say "Checking the file"
file="$(cd "$(dirname "$file")" && pwd)/$(basename "$file")"
name="$(basename "$file" .tar)"
[[ "$name" =~ ^sales-agent-[0-9]{8}T[0-9]{6}Z$ ]] || die "this is not a backup file name"
if [ -r "$file.sha256" ]; then
  (cd "$(dirname "$file")" && sha256sum --quiet -c "$name.tar.sha256") || die "the file is damaged"
else
  echo "note: $name.tar.sha256 is missing; only the inner checksums are used"
fi
# Exactly these entries: an archive must not be able to write anywhere else.
expected="$(printf '%s\n' "$name/" "$name"/{MANIFEST.txt,SHA256SUMS,app.dump.age,keycloak.dump.age,realm.json.age,roles.sql.age} | LC_ALL=C sort)"
[ "$(tar -tf "$file" | LC_ALL=C sort)" = "$expected" ] || die "unexpected content in the archive"
tar -C "$work" --no-same-owner -xf "$file"
parts="$work/$name"
(cd "$parts" && sha256sum --quiet -c SHA256SUMS) || die "a part of the backup is damaged"
manifest() { sed -n "s/^$1=//p" "$parts/MANIFEST.txt"; }
db="$(manifest app_database)" superuser="$(manifest app_superuser)"
[[ "$db" =~ ^[a-z_][a-z0-9_]*$ && "$superuser" =~ ^[a-z_][a-z0-9_]*$ ]] || die "bad manifest"

# Decrypts into a pipe, never into a file.
open_part() { age -d -i "$identity" "$parts/$1.age"; }
pg_tool() { docker run --rm -i --network none postgres:16-alpine "$@"; }
listing="$(open_part app.dump | pg_tool pg_restore --list)" \
  || die "the application dump cannot be read (wrong private key?)"
[[ "$listing" == *"TABLE DATA public tenants "* ]] || die "the application dump is incomplete"
listing="$(open_part keycloak.dump | pg_tool pg_restore --list)" || die "the Keycloak dump cannot be read"
[[ "$listing" == *"TABLE DATA public realm "* ]] || die "the Keycloak dump is incomplete"
open_part roles.sql | grep -c '^CREATE ROLE app_owner;' >/dev/null || die "the roles file cannot be read"
open_part realm.json | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["realm"] != "sales-agent")' \
  || die "the realm settings cannot be read"
echo "ok: created $(manifest created_utc), commit $(manifest git_commit), migration $(manifest migration)"
[ "$mode" != check ] || exit 0

# The superuser already exists in a new database; its old password must not come back.
roles_without_superuser() { open_part roles.sql | grep -vE "^(CREATE|ALTER) ROLE \"?$superuser\"?[ ;]"; }

if [ "$mode" = drill ]; then
  say "Restoring into a throwaway database (no network, memory only)"
  drill="sales-agent-drill-$$"
  password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  POSTGRES_PASSWORD="$password" docker run -d --name "$drill" --network none \
    --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD -e POSTGRES_USER="$superuser" -e POSTGRES_DB="$db" \
    postgres:16-alpine >/dev/null
  # TCP, not the socket: the image's temporary start-up server has only the socket.
  for _ in $(seq 60); do
    if docker exec "$drill" pg_isready -q -h 127.0.0.1 -U "$superuser" -d "$db"; then break; fi
    sleep 1
  done
  in_drill() { docker exec -i "$drill" "$@"; }
  roles_without_superuser | in_drill psql -q -U "$superuser" -d postgres -v ON_ERROR_STOP=1 >/dev/null
  open_part app.dump | in_drill pg_restore -U "$superuser" -d "$db" --exit-on-error
  in_drill psql -q -U "$superuser" -d postgres -c "create role keycloak login" \
    -c "create database keycloak owner keycloak" </dev/null
  open_part keycloak.dump | in_drill pg_restore -U "$superuser" -d keycloak --exit-on-error
  one() { in_drill psql -U "$superuser" -d "$1" -Atqc "$2" </dev/null; }
  [ "$(one "$db" 'select version_num from alembic_version')" = "$(manifest migration)" ] \
    || die "wrong migration after the restore"
  [ "$(one keycloak "select count(*) from realm where name = 'sales-agent'")" = 1 ] \
    || die "the realm is missing after the restore"
  users="$(one keycloak "select count(*) from user_entity u join realm r on r.id = u.realm_id where r.name = 'sales-agent'")"
  echo "ok: tenants $(one "$db" 'select count(*) from tenants'), conversations $(one "$db" 'select count(*) from conversations'), leads $(one "$db" 'select count(*) from leads'), login users $users"

  key_file=""
  if [ -r "$ENV_FILE" ]; then key_file="$(env_value DATA_KEYS_FILE)"; fi
  if [ -n "$key_file" ] && [ -e "$key_file" ]; then
    say "Can the current encryption key read the restored data?"
    image="sales-agent-api:${IMAGE_TAG:-$(git -C "$ROOT" rev-parse --short=12 HEAD)}"
    POSTGRES_PASSWORD="$password" docker run --rm --network "container:$drill" --cap-drop ALL \
      -e POSTGRES_PASSWORD -e POSTGRES_USER="$superuser" -e POSTGRES_DB="$db" -e POSTGRES_HOST=127.0.0.1 \
      -e DATA_KEYS_FILE=/run/keys/data-keys.json -v "$key_file:/run/keys/data-keys.json:ro" \
      "$image" python -m app.crypto.check_keys --verify \
      || die "the encryption key does not fit this backup"
  else
    echo "note: no key file on this machine, so decryption was NOT checked"
  fi
  say "Drill passed. The throwaway database is removed now."
  exit 0
fi

# ---- apply ------------------------------------------------------------------------
load_db_names
[ "$db" = "$APP_DB" ] && [ "$superuser" = "$APP_DB_USER" ] \
  || die "POSTGRES_DB or POSTGRES_USER in $ENV_FILE differ from the backup"
for service in api keycloak maintenance-worker web; do
  [ -z "$(compose ps -q --status running "$service")" ] || die "$service is running: this is not a new server. Nothing was changed"
done
say "Starting only the databases"
compose up -d --wait postgres keycloak-db
[ "$(app_sql "$COUNT_TABLES")" = 0 ] || die "the application database is not empty. Nothing was changed"
[ "$(kc_sql "$COUNT_TABLES")" = 0 ] || die "the Keycloak database is not empty. Nothing was changed"

if [ "${RESTORE_CONFIRM:-}" != "$name" ]; then
  read -r -p "Type the backup name ($name) to restore it into these empty databases: " answer
  [ "$answer" = "$name" ] || die "not confirmed. Nothing was changed"
fi
say "Restoring"
roles_without_superuser | app_pg psql -q -U "$APP_DB_USER" -d postgres -v ON_ERROR_STOP=1 >/dev/null
open_part app.dump | app_pg pg_restore -U "$APP_DB_USER" -d "$APP_DB" --exit-on-error
open_part keycloak.dump | kc_pg pg_restore -U keycloak -d keycloak --exit-on-error
say "Restored. Now run: SKIP_BACKUP=1 bash scripts/prod/deploy.sh"
echo "It sets the passwords from the env file and starts the services."
echo "Then check the encryption key: docs/deployment/backup-restore.md"
