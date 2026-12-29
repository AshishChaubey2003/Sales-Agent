#!/usr/bin/env bash
# CI-only: platform password missing ya galat ho to sirf admin endpoints band hon.
# API container ko dobara banata hai, end me sahi password ke saath wapas laata hai.
set -euo pipefail
: "${PLATFORM_ADMIN_TOKEN:?}" "${APP_PLATFORM_PASSWORD:?}"
BASE="http://127.0.0.1:${API_HOST_PORT:-8001}"

expect() {
  got="$(curl -s -o /dev/null -w '%{http_code}' -H "X-Admin-Token: $PLATFORM_ADMIN_TOKEN" "$BASE$2")"
  if [ "$got" != "$3" ]; then echo "FAIL: $1 (got $got, want $3)" >&2; exit 1; fi
  echo "ok: $1"
}

APP_PLATFORM_PASSWORD="" docker compose up -d --wait api
expect "missing password closes admin endpoints" /tenants/none 503
expect "missing password keeps the rest of the API up" /health/db 200

APP_PLATFORM_PASSWORD="wrong" docker compose up -d --wait api
expect "wrong password closes admin endpoints" /tenants/none 503
expect "wrong password keeps the rest of the API up" /health/db 200

docker compose up -d --wait api
expect "correct password opens admin endpoints" /tenants/none 404
