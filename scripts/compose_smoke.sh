#!/usr/bin/env bash
# CI-only smoke test against the running Docker Compose stack.
# Expects PLATFORM_ADMIN_TOKEN in the environment. Never prints it.
set -euo pipefail
: "${PLATFORM_ADMIN_TOKEN:?}"
BASE="http://127.0.0.1:${API_HOST_PORT:-8001}"

code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
expect() {
  if [ "$2" != "$3" ]; then echo "FAIL: $1 (got $2, want $3)" >&2; exit 1; fi
  echo "ok: $1"
}

slug="ci-$(date +%s)"
body="{\"slug\":\"$slug\",\"name\":\"CI Tenant\"}"
hdr_json="Content-Type: application/json"

expect "GET /health" "$(code "$BASE/health")" 200
expect "GET /health/db (runtime role connects)" "$(code "$BASE/health/db")" 200
expect "GET /health/redis" "$(code "$BASE/health/redis")" 200
expect "POST /tenants without token is rejected" \
  "$(code -X POST -H "$hdr_json" -d "$body" "$BASE/tenants")" 401
expect "POST /tenants with wrong token is rejected" \
  "$(code -X POST -H "$hdr_json" -H "X-Admin-Token: wrong" -d "$body" "$BASE/tenants")" 401
expect "POST /tenants with admin token creates tenant" \
  "$(code -X POST -H "$hdr_json" -H "X-Admin-Token: $PLATFORM_ADMIN_TOKEN" -d "$body" "$BASE/tenants")" 201
expect "duplicate slug returns 409" \
  "$(code -X POST -H "$hdr_json" -H "X-Admin-Token: $PLATFORM_ADMIN_TOKEN" -d "$body" "$BASE/tenants")" 409
expect "GET /tenants/<slug> returns tenant" \
  "$(code -H "X-Admin-Token: $PLATFORM_ADMIN_TOKEN" "$BASE/tenants/$slug")" 200
expect "GET /tenants lists tenants" \
  "$(code -H "X-Admin-Token: $PLATFORM_ADMIN_TOKEN" "$BASE/tenants?limit=5")" 200
for status in suspended active; do
  expect "PATCH /tenants/<slug> sets $status" \
    "$(code -X PATCH -H "$hdr_json" -H "X-Admin-Token: $PLATFORM_ADMIN_TOKEN" -d "{\"status\":\"$status\"}" "$BASE/tenants/$slug")" 200
done
# P3-1: business endpoints stack me lage hue hain aur bina token ke kuch nahi dete.
for path in business-profile business-hours business-hours/status products services catalog; do
  expect "GET /tenants/<id>/$path without a token is rejected" \
    "$(code "$BASE/tenants/00000000-0000-0000-0000-000000000000/$path")" 401
done
expect "products have no DELETE route" \
  "$(code -X DELETE "$BASE/tenants/00000000-0000-0000-0000-000000000000/products/00000000-0000-0000-0000-000000000000")" 405

echo "compose smoke test passed"
