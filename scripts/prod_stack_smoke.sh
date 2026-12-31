#!/usr/bin/env bash
# CI only: the whole production story with real containers and throwaway data.
# Install, first owner, login, chat, closed doors, backup, update, disaster recovery.
# It deletes this stack's volumes in the middle, so it refuses to run outside CI.
set -euo pipefail
: "${CI:?only for CI}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export SALES_AGENT_CI_TEST=1
HOST=sales-agent.ci.test
IP=127.0.0.1
WORK="$(mktemp -d)"
export BACKUP_DIR="$WORK/backups" OWNER_PASSWORD
OWNER_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
echo "::add-mask::$OWNER_PASSWORD"
KEY_FILE=/etc/sales-agent/data-keys.json

dc() { bash scripts/prod/compose.sh "$@"; }
step() { echo; echo "######## $*"; }
ok() { echo "ok: $*"; }
bad() { echo "FAIL: $*" >&2; exit 1; }
refuses() { # text that must appear, command...
  local want="$1" out; shift
  if out="$("$@" 2>&1 </dev/null)"; then bad "should have been refused: $*"; fi
  grep -qF -- "$want" <<<"$out" || { echo "$out" >&2; bad "refused for another reason: $*"; }
  ok "refused: $want"
}
code() { curl -sk --max-time 20 --resolve "$HOST:443:$IP" -o /dev/null -w '%{http_code}' "$@"; }

step "Secrets"
age-keygen -o "$WORK/pc.key" 2>/dev/null
age-keygen -o "$WORK/other.key" 2>/dev/null
new_secrets() {
  sudo --preserve-env=CI,SALES_AGENT_CI_TEST python3 scripts/prod/init_secrets.py --host "$HOST" --no-prompt \
    --groq-model ci/no-model --backup-recipient "$(age-keygen -y "$WORK/pc.key")"
}
out="$(new_secrets)"
echo "$out"
grep '^[A-Z_]*\(PASSWORD\|TOKEN\|SECRET\)=' .env.production | cut -d= -f2 | while read -r value; do
  [ -n "$value" ] || continue  # empty optional secret (e.g. an unset tunnel token): nothing to mask
  echo "::add-mask::$value"
  if grep -qF -- "$value" <<<"$out"; then bad "a secret was printed"; fi
done
[ "$(stat -c '%a %u' .env.production)" = "600 $(id -u)" ] || bad "env file mode or owner"
[ "$(sudo stat -c '%a %u' "$KEY_FILE")" = "600 10001" ] || bad "key file mode or owner"
refuses "already exists" new_secrets
# Not a real key: the assistant is configured, but no test sends it a message.
sed -i 's/^GROQ_API_KEY=.*/GROQ_API_KEY=ci-placeholder-not-a-real-key/' .env.production
echo "CADDY_GLOBAL_OPTIONS=local_certs" >>.env.production
PLATFORM_ADMIN_TOKEN="$(sed -n 's/^PLATFORM_ADMIN_TOKEN=//p' .env.production)"
export PLATFORM_ADMIN_TOKEN

step "First installation"
bash scripts/prod/deploy.sh

step "What is open on this machine?"
# Real host bindings only; `docker ps` also lists ports that an image merely mentions.
# shellcheck disable=SC2016  # $n, $p and $b belong to the Docker template
published="$(docker ps -q | xargs docker inspect -f '{{$n := .Name}}{{range $p, $b := .NetworkSettings.Ports}}{{range $b}}{{$n}} {{.HostIp}}:{{.HostPort}}>{{$p}} {{end}}{{end}}' | xargs -n 2 | LC_ALL=C sort)"
echo "$published"
# Loopback only: web binds 80/443 to 127.0.0.1, never 0.0.0.0, so nothing is on the
# server's public interface. The public ingress is Cloudflare Tunnel (cloudflared),
# which is not started here (no token in CI).
[ "$published" = "/sales-agent-prod-web-1 127.0.0.1:443>443/tcp
/sales-agent-prod-web-1 127.0.0.1:80>80/tcp" ] || bad "unexpected published ports"
for port in 5432 6379 8000 8001 8080 8090 9000; do
  if timeout 3 bash -c "exec 3<>/dev/tcp/127.0.0.1/$port" 2>/dev/null; then bad "port $port is open"; fi
done
ok "only 80 and 443, and only on loopback"
# The user of each service's main process, seen from the host.
uids() { ps -o uid= -p "$(docker inspect -f '{{.State.Pid}}' "sales-agent-prod-$1-1")" | xargs; }
for pair in web:10001 api:10001 maintenance-worker:10001 keycloak:1000 postgres:70 keycloak-db:70 redis:999; do
  found="$(uids "${pair%:*}")"
  [ "$found" = "${pair#*:}" ] || bad "${pair%:*} runs as uid $found"
done
ok "no service runs as root"
probe='import socket,sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 4)'
dc exec -T api python -c "$probe" api.groq.com 443 && ok "the API reaches the internet (Groq)"
if dc exec -T maintenance-worker python -c "$probe" api.groq.com 443 2>/dev/null; then bad "the worker reaches the internet"; fi
if dc exec -T api python -c "$probe" keycloak-db 5432 2>/dev/null; then bad "the API reaches the login database"; fi
found="$(dc exec -T web wget -q -T 4 -O /dev/null http://postgres:5432 2>&1 || true)"
[[ "$found" == *"bad address"* ]] || bad "Caddy finds the database: $found"
ok "networks are separated"
found="$(dc exec -T api env)"
[[ "$found" == *APP_RUNTIME_PASSWORD=* ]] || bad "cannot read the API's settings"
if grep -qE '^(POSTGRES_(USER|PASSWORD)|APP_OWNER_PASSWORD|APP_MAINTENANCE_PASSWORD|KEYCLOAK_ADMIN)' <<<"$found"; then
  bad "the API has an owner password"
fi
found="$(dc exec -T maintenance-worker python -m app.database.maintenance_worker status)"
[[ "$found" == *'"apply": false'* && "$found" != *'"apply": true'* ]] || bad "the worker is not a dry run"
ok "the worker is a dry run"

step "Addresses"
bash scripts/prod_route_smoke.sh "$HOST" "$IP"

step "First owner"
owner() { printf '%s\n' "$OWNER_PASSWORD" | dc run --rm -T first-owner "$@" --password-stdin; }
owner --slug demo --name "Demo Shop" --email owner@demo.example | tee "$WORK/owner.txt"
grep -q "owner access: granted" "$WORK/owner.txt" || bad "no access granted"
if grep -qF -- "$OWNER_PASSWORD" "$WORK/owner.txt"; then bad "the password was printed"; fi
owner --slug demo --name "Demo Shop" --email owner@demo.example | grep "owner access: already there"
refuses "already has another owner" dc run --rm -T first-owner --slug demo --name x --email second@demo.example --password-stdin
owner --slug other --name "Other Shop" --email other@demo.example >"$WORK/other.txt"
id_of() { sed -n 's/^tenant id .*: //p' "$1"; }
printf '{"tenant": "%s", "other_tenant": "%s"}' "$(id_of "$WORK/owner.txt")" "$(id_of "$WORK/other.txt")" >"$WORK/state.json"
login() { python3 scripts/prod_login_smoke.py "$HOST" "$IP" owner@demo.example "$WORK/state.json" "$1"; }
login setup

step "Customer chat"
from_state() { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])" "$WORK/state.json" "$1"; }
sed -i "s/^CHAT_TENANT_ID=.*/CHAT_TENANT_ID=$(from_state tenant)/; s/^CHAT_PUBLIC_KEY=.*/CHAT_PUBLIC_KEY=$(from_state chat_key)/" .env.production
dc build web
dc up -d --wait web
dc exec -T web grep -rqF -- "$(from_state chat_key)" /srv/chat && ok "the chat page has its public key"
if dc exec -T web grep -rqE 'https?://(localhost|127\.0\.0\.1)|gsk_[A-Za-z0-9]{20}' /srv; then bad "local address or key in a bundle"; fi
session() { # origin, extra curl arguments
  local origin="$1"; shift
  code -X POST "https://$HOST/api/public/v1/sessions" -H "Origin: $origin" -H 'Content-Type: application/json' \
    -d "{\"tenant_id\":\"$(from_state tenant)\",\"public_key\":\"$(from_state chat_key)\"}" "$@"
}
[ "$(session "https://$HOST")" = 201 ] || bad "the chat cannot start"
[ "$(session https://evil.example)" = 403 ] || bad "a foreign website can use the chat"
ok "chat starts here and nowhere else"

step "Visitor address and limits"
last=""
for n in $(seq 8); do last="$(session "https://$HOST" -H "X-Forwarded-For: 198.51.100.$n" -H "Forwarded: for=198.51.100.$n")"; done
[ "$last" = 429 ] || bad "a faked address avoids the limit (got $last)"
ok "faked addresses do not avoid the limit"
web_ip="$(docker inspect -f '{{(index .NetworkSettings.Networks "sales-agent-prod_public").IPAddress}}' sales-agent-prod-web-1)"
docker run --rm --network sales-agent-prod_public --add-host "$HOST:$web_ip" --entrypoint wget postgres:16-alpine \
  -q -O /dev/null --no-check-certificate --header "Origin: https://$HOST" --header 'Content-Type: application/json' \
  --post-data "{\"tenant_id\":\"$(from_state tenant)\",\"public_key\":\"$(from_state chat_key)\"}" \
  "https://$HOST/api/public/v1/sessions" || bad "another visitor is blocked too: addresses are mixed up"
ok "another visitor is not affected"

step "Keycloak console, only from this machine (SSH tunnel end)"
dc --profile console up -d --wait --wait-timeout 240 keycloak-console
curl -sf --max-time 20 -o /dev/null http://172.30.10.31:8080/kc/admin/master/console/ || bad "console not reachable"
[ "$(code "https://$HOST/kc/admin/")" = 404 ] || bad "console is public"
CONSOLE_NO_WAIT=1 bash scripts/prod/keycloak_console.sh >/dev/null
[ -z "$(dc --profile console ps -q keycloak-console)" ] || bad "console still runs"
ok "console opens, is private, and closes"

step "Backup"
bash scripts/prod/backup.sh
file="$(ls "$BACKUP_DIR"/daily/*.tar)"
if grep -qaE 'CREATE ROLE|PGDMP|SCRAM-SHA|"realm"' "$file"; then bad "readable data in the backup"; fi
found="$(tar -tf "$file")"
[[ "$found" == *app.dump.age* && "$found" != *env* && "$found" != *keys* ]] || bad "wrong content: $found"
[ "$(stat -c %a "$file")" = 600 ] || bad "backup file mode"
bash scripts/prod/restore.sh check "$file" --identity "$WORK/pc.key"
refuses "cannot be read" bash scripts/prod/restore.sh check "$file" --identity "$WORK/other.key"
mkdir "$WORK/damaged"; cp "$file" "$WORK/damaged/"
printf 'x' | dd of="$WORK/damaged/$(basename "$file")" bs=1 seek=9000 conv=notrunc status=none
refuses "damaged" bash scripts/prod/restore.sh check "$WORK/damaged/$(basename "$file")" --identity "$WORK/pc.key"
refuses "this is not a new server" bash scripts/prod/restore.sh apply "$file" --identity "$WORK/pc.key"
bash scripts/prod/restore.sh drill "$file" --identity "$WORK/pc.key"
[ -z "$(docker ps -aq --filter name=sales-agent-drill)" ] || bad "the drill database is still there"
sudo --preserve-env=BACKUP_DIR bash scripts/prod/backup_secrets.sh
secrets_file="$(ls "$BACKUP_DIR"/secrets/*.age)"

step "Memory after start (for the record)"
docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}'

step "Update: the same command again, with a backup first"
bash scripts/prod/deploy.sh >"$WORK/update.txt" || { cat "$WORK/update.txt"; bad "update failed"; }
grep -q "backing up before any migration" "$WORK/update.txt"
[ "$(find "$BACKUP_DIR/daily" -name '*.tar' | wc -l)" = 2 ] || bad "no backup before the update"
login again

step "Disaster: server lost. New server from the two backups"
file="$(find "$BACKUP_DIR/daily" -name '*.tar' | sort | tail -n 1)"
refuses "would delete the databases" dc down -v
dc down
docker volume rm sales-agent-prod_postgres_data sales-agent-prod_keycloak_db_data sales-agent-prod_redis_data >/dev/null
rm .env.production
sudo rm "$KEY_FILE"
age -d -i "$WORK/pc.key" "$secrets_file" | sudo tar -C / --same-owner -xpf -
python3 scripts/prod/check_env.py
RESTORE_CONFIRM="$(basename "$file" .tar)" bash scripts/prod/restore.sh apply "$file" --identity "$WORK/pc.key"
SKIP_BACKUP=1 bash scripts/prod/deploy.sh >"$WORK/again.txt" || { cat "$WORK/again.txt"; bad "start after the restore failed"; }
login again
refuses "this is not a new server" bash scripts/prod/restore.sh apply "$file" --identity "$WORK/pc.key"

echo
echo "production stack smoke test passed"
