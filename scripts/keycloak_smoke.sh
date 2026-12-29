#!/usr/bin/env bash
# Keycloak realm import hua ya nahi. Koi secret print nahi hota.
set -euo pipefail
BASE="http://localhost:${KEYCLOAK_HOST_PORT:-8080}"

doc="$(curl -sf "$BASE/realms/sales-agent/.well-known/openid-configuration")" ||
  { echo "FAIL: discovery document not reachable" >&2; exit 1; }

python3 -c '
import json, sys
doc, base = json.loads(sys.argv[1]), sys.argv[2]
assert doc["issuer"] == base + "/realms/sales-agent", "issuer: " + doc["issuer"]
assert "S256" in doc["code_challenge_methods_supported"]
assert doc["jwks_uri"].endswith("/protocol/openid-connect/certs")
' "$doc" "$BASE"
echo "ok: discovery document for realm sales-agent"

curl -sf "$BASE/realms/sales-agent/protocol/openid-connect/certs" | grep -q '"RS256"' ||
  { echo "FAIL: no RS256 signing key" >&2; exit 1; }
echo "ok: signing keys published"
