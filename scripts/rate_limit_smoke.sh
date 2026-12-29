#!/usr/bin/env bash
# CI-only: rate limits asli Compose stack par, aur Redis band hone par kya hota hai.
# Redis container ko rokta aur wapas chalata hai. Volume ko nahi chhoota.
set -euo pipefail
: "${PLATFORM_ADMIN_TOKEN:?}"
BASE="http://127.0.0.1:${API_HOST_PORT:-8001}"

code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
expect() {
  if [ "$2" != "$3" ]; then echo "FAIL: $1 (got $2, want $3)" >&2; exit 1; fi
  echo "ok: $1"
}
admin() { code -H "X-Admin-Token: $1" "${@:2}" "$BASE/tenants/none"; }

# Pehle ke scripts ke galat tokens ki ginti khatam hone do.
sleep 61
expect "admin token works before the limit" "$(admin "$PLATFORM_ADMIN_TOKEN")" 404
for n in 1 2 3 4 5; do
  # Har baar naya jhootha pata: us par bharosa nahi hona chahiye.
  expect "wrong admin token $n of 5" "$(admin wrong -H "X-Forwarded-For: 203.0.113.$n")" 401
done
expect "sixth wrong token is limited, faked address does not help" \
  "$(admin wrong -H "X-Forwarded-For: 203.0.113.99")" 429
expect "correct token waits too" "$(admin "$PLATFORM_ADMIN_TOKEN")" 429
wait_for="$(curl -s -D - -o /dev/null -H "X-Admin-Token: wrong" "$BASE/tenants/none" \
  | tr -d '\r' | awk 'tolower($1) == "retry-after:" {print $2}')"
if ! [[ "$wait_for" =~ ^[0-9]+$ ]] || [ "$wait_for" -lt 1 ] || [ "$wait_for" -gt 60 ]; then
  echo "FAIL: Retry-After is not between 1 and 60" >&2; exit 1
fi
echo "ok: Retry-After is between 1 and 60"
sleep "$wait_for"
expect "correct token works after Retry-After" "$(admin "$PLATFORM_ADMIN_TOKEN")" 404

docker compose stop redis
expect "Redis down: admin endpoints close" "$(admin "$PLATFORM_ADMIN_TOKEN")" 503
expect "Redis down: GET /health/redis" "$(code "$BASE/health/redis")" 503
expect "Redis down: normal endpoints still answer" "$(code "$BASE/auth/me")" 401
expect "Redis down: database health" "$(code "$BASE/health/db")" 200

docker compose up -d --wait redis
sleep 3 # API Redis se 2 second baad dobara poochti hai
expect "Redis back: admin endpoints open" "$(admin "$PLATFORM_ADMIN_TOKEN")" 404
expect "Redis back: GET /health/redis" "$(code "$BASE/health/redis")" 200
echo "rate limit smoke test passed"
