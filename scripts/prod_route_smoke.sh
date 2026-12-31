#!/usr/bin/env bash
# Which addresses does the production entry point answer? Read-only: safe against any
# installation.   bash scripts/prod_route_smoke.sh PUBLIC_HOST [IP]
# With an IP (for example 127.0.0.1 in CI) DNS is not used and the certificate is not
# checked; without it the real name and certificate must work.
set -euo pipefail
HOST="${1:?public hostname}"
CURL=(curl -s --max-time 30 --path-as-is)
if [ -n "${2:-}" ]; then
  CURL+=(-k --resolve "$HOST:443:$2" --resolve "$HOST:80:$2")
fi
TENANT=00000000-0000-4000-8000-000000000000
fails=0

expect() { # expected codes, path, extra curl arguments
  local want="$1" path="$2" got; shift 2
  got="$("${CURL[@]}" -o /dev/null -w '%{http_code}' "$@" "https://$HOST$path" || true)"
  if [[ " $want " == *" $got "* ]]; then
    echo "ok: $got $path"
  else
    echo "FAIL: $path gave $got, expected $want" >&2; fails=$((fails + 1))
  fi
}
has() { # description, text, pattern
  if grep -qiE -- "$3" <<<"$2"; then echo "ok: $1"; else echo "FAIL: $1" >&2; fails=$((fails + 1)); fi
}

echo "--- pages people need"
expect 200 /
expect 200 /admin/
expect 308 /admin
expect 200 /widget.js
script="$("${CURL[@]}" "https://$HOST/admin/" | grep -oE '/admin/assets/[A-Za-z0-9_.-]+\.js' | head -n 1 || true)"
expect 200 "${script:-/admin/assets/script-not-found}"
expect 200 /api/health
expect 401 /api/auth/me
expect 200 /kc/realms/sales-agent/.well-known/openid-configuration
expect 200 /kc/realms/sales-agent/protocol/openid-connect/certs
# The dashboard's own data: reaches the API, which asks for a login.
for part in stats leads conversations handoffs widget settings products business-profile business-hours/status catalog; do
  expect 401 "/api/tenants/$TENANT/$part"
done
expect 401 "/api/public/v1/conversations/$TENANT"

echo "--- closed: API documentation, detail health checks, platform admin"
for path in /docs /redoc /openapi.json /api/docs /api/redoc /api/openapi.json /api/docs/oauth2-redirect \
  /api /api/ /api/health/db /api/health/redis /api/health/keys \
  /tenants /tenants/demo /api/tenants /api/tenants/ "/api/tenants?limit=5" /api/tenants/demo /api/tenants/demo/ \
  "/api/tenants/$TENANT" "/api/tenants/$TENANT/" /API/tenants /api/TENANTS /api/tenants/demo/settings; do
  expect 404 "$path"
done
expect 404 /api/tenants -X POST -H 'X-Admin-Token: anything' -H 'Content-Type: application/json' -d '{}'
expect 404 /api/tenants/demo -X PATCH -H 'X-Admin-Token: anything' -H 'Content-Type: application/json' -d '{}'

echo "--- closed: Keycloak administration"
for path in /kc /kc/ /kc/admin /kc/admin/ /kc/admin/master/console/ /kc/admin/realms /kc/admin/realms/sales-agent/users \
  /kc/realms/master /kc/realms/master/ /kc/realms/master/protocol/openid-connect/token \
  /kc/realms/master/.well-known/openid-configuration /kc/realms/sales-agent2 /kc/health /kc/health/ready /kc/metrics \
  /kc/realms/sales-agent/clients-registrations/openid-connect /KC/admin /kc/ADMIN /admin/realms /realms/master; do
  expect 404 "$path"
done

echo "--- closed: other spellings of the same paths"
for path in //api/tenants /api//tenants /api/./tenants /api/x/../tenants /api/tenants/. /api/%74enants /api%2Ftenants \
  /api/tenants%2F /api/tenants/%2e "/api/tenants/$TENANT/.." "/api/tenants/$TENANT/../" "/api/tenants/$TENANT/%2e%2e" \
  "/api/tenants/$TENANT/%2e%2e/%2e%2e/tenants" "/api/tenants/$TENANT/%252e%252e" "/api/tenants/$TENANT//" "/api/tenants/$TENANT%2F" \
  "/api/tenants;x" "/api/tenants/demo;x=1" /api/public/v1/../../tenants /api/public/v1/%2e%2e/%2e%2e/tenants /api/public/v1/..%2f..%2ftenants \
  '/api/public/v1\..\..\tenants' /api/public/v1/..%5c..%5ctenants \
  /kc//admin /kc/./admin /kc/realms/../admin /kc/%61dmin /kc/realms/%6daster /kc/realms//master /kc%2Fadmin \
  /kc/realms/sales-agent/../master /kc/realms/sales-agent/%2e%2e/master "/kc/realms/sales-agent/..;/master" "/kc/admin;x" \
  "/kc/realms/master;x" "/kc/realms/sales-agent;/../master" /kc/resources/../admin /kc/resources/%2e%2e/admin \
  /kc/realms/sales-agent/%63lients-registrations/default /kc/realms/sales-agent//clients-registrations/default \
  /admin/../api/tenants /admin/%2e%2e/%2e%2e/etc/passwd /.%2e/etc/passwd; do
  expect "400 404" "$path"
done

echo "--- headers, sizes, redirect"
head="$("${CURL[@]}" -D - -o /dev/null "https://$HOST/admin/" || true)"
has "dashboard has a content security policy" "$head" '^content-security-policy: .*frame-ancestors .none'
has "HSTS is on" "$head" '^strict-transport-security: max-age=31536000'
has "MIME sniffing is off" "$head" '^x-content-type-options: nosniff'
if grep -qi '^server:' <<<"$head"; then echo "FAIL: Server header is shown" >&2; fails=$((fails + 1)); fi
plain="$("${CURL[@]}" -D - -o /dev/null "http://$HOST/admin/?x=1" || true)"
has "http goes to https" "$plain" "^location: https://$HOST/admin/\?x=1"
expect 413 /api/public/v1/sessions -X POST -H 'Content-Type: application/json' --data-binary @<(head -c 300000 /dev/zero | tr '\0' 'a')
issuer="$("${CURL[@]}" "https://$HOST/kc/realms/sales-agent/.well-known/openid-configuration" || true)"
has "issuer is the public address" "$issuer" "\"issuer\":\"https://$HOST/kc/realms/sales-agent\""
if grep -qE 'http://|localhost|:8080' <<<"$issuer"; then echo "FAIL: an internal address is in the login settings" >&2; fails=$((fails + 1)); fi

[ "$fails" = 0 ] || { echo "$fails route checks FAILED" >&2; exit 1; }
echo "route smoke test passed"
