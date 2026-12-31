#!/usr/bin/env bash
# One encrypted backup file: both databases, the database roles, the realm settings.
#   bash scripts/prod/backup.sh
#
# * Every part is encrypted with `age` while it is written; no readable dump ever
#   touches the disk. Only the private key on your own PC can open it.
# * .env.production and the encryption key file are NOT in it, on purpose: see
#   backup_secrets.sh. You need both backups to restore.
# * Keeps the 7 newest daily and 4 newest weekly files; nothing else is deleted.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need docker age sha256sum tar flock
load_db_names
KEEP_DAILY=7
KEEP_WEEKLY=4

RECIPIENT="$(env_value BACKUP_AGE_RECIPIENT)"
[[ "$RECIPIENT" =~ ^age1[a-z0-9]{58}$ ]] \
  || die "BACKUP_AGE_RECIPIENT in $ENV_FILE is not an age public key (age1...). See docs/deployment/backup-restore.md"
{ mkdir -p "$BACKUP_DIR/daily" "$BACKUP_DIR/weekly" 2>/dev/null && [ -w "$BACKUP_DIR/daily" ]; } \
  || die "cannot write to $BACKUP_DIR (runbook, step 21)"
app_version="$(app_sql 'select version_num from alembic_version')" \
  || die "the application database is not running or not set up yet"

# Two backups at once would mix up the clean-up.
exec 9>"$BACKUP_DIR/.lock"
flock -n 9 || die "another backup is running"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
name="sales-agent-$stamp"
work="$(mktemp -d "$BACKUP_DIR/.partial-XXXXXX")"
trap 'rm -rf -- "${work:?}"' EXIT
mkdir "$work/$name"
seal() { age -r "$RECIPIENT" -o "$work/$name/$1.age"; }

say "Application database"
app_pg pg_dump -U "$APP_DB_USER" -d "$APP_DB" -Fc </dev/null | seal app.dump
say "Database roles"
app_pg pg_dumpall -U "$APP_DB_USER" --globals-only </dev/null | seal roles.sql
say "Keycloak database"
kc_pg pg_dump -U keycloak -d keycloak -Fc </dev/null | seal keycloak.dump
say "Realm settings"
compose run --rm -T realm-export </dev/null | seal realm.json

# Not secret: tells you which code and which database version belong together.
cat >"$work/$name/MANIFEST.txt" <<MANIFEST
created_utc=$stamp
git_commit=$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)
migration=$app_version
app_database=$APP_DB
app_superuser=$APP_DB_USER
MANIFEST

cd "$work/$name"
for part in app.dump roles.sql keycloak.dump realm.json; do
  # age's own header is about 200 bytes; an empty dump would be that small.
  [ "$(stat -c %s "$part.age")" -gt 600 ] || die "$part looks empty; no backup was kept"
  [ "$(head -c 22 "$part.age")" = "age-encryption.org/v1" ] || die "$part is not encrypted"
done
sha256sum -- *.age MANIFEST.txt >SHA256SUMS
cd "$work"
tar -cf "$name.tar" "$name"
sha256sum "$name.tar" >"$name.tar.sha256"
mv "$name.tar.sha256" "$name.tar" "$BACKUP_DIR/daily/"
sync

# The first backup of an ISO week also becomes the weekly one.
week="$(date -u +%GW%V)"
if [ "$(cat "$BACKUP_DIR/weekly/last-week" 2>/dev/null || true)" != "$week" ]; then
  cp "$BACKUP_DIR/daily/$name.tar" "$BACKUP_DIR/daily/$name.tar.sha256" "$BACKUP_DIR/weekly/"
  echo "$week" >"$BACKUP_DIR/weekly/last-week"
fi

# Clean-up runs only after a complete new backup, and only on our own file names.
prune() {
  local folder="$1" keep="$2" old
  find "$folder" -maxdepth 1 -type f -name 'sales-agent-????????T??????Z.tar' -printf '%f\n' \
    | LC_ALL=C sort -r | tail -n "+$((keep + 1))" | while read -r old; do
      rm -f -- "${folder:?}/${old:?}" "${folder:?}/${old:?}.sha256"
    done
}
prune "$BACKUP_DIR/daily" "$KEEP_DAILY"
prune "$BACKUP_DIR/weekly" "$KEEP_WEEKLY"

say "Backup ready: $BACKUP_DIR/daily/$name.tar ($(du -h "$BACKUP_DIR/daily/$name.tar" | cut -f1))"
echo "Copy it to your PC. It is proven good only after a restore drill (docs/deployment/backup-restore.md)."
