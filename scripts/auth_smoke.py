"""Asli Keycloak token se API ki jaanch (CI aur local development).

Ek temporary user banata hai, browser jaisa login (authorization code + PKCE)
karta hai, GET /auth/me call karta hai aur user ko mita deta hai.
Chahiye: KEYCLOAK_ADMIN_PASSWORD. Password ya token kabhi print nahi hote.
"""

import base64
import hashlib
import html
import http.cookiejar
import json
import os
import re
import secrets
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid

KEYCLOAK = f"http://localhost:{os.environ.get('KEYCLOAK_HOST_PORT') or '8080'}"
API = f"http://localhost:{os.environ.get('API_HOST_PORT') or '8001'}"
REALM = "sales-agent"
REDIRECT = "http://localhost:5173/callback"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


class LocalCookies(http.cookiejar.DefaultCookiePolicy):
    # Keycloak cookie par Secure lagata hai; ye script sirf localhost par chalti hai.
    def return_ok_secure(self, cookie: object, request: object) -> bool:
        return True


def browser() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        NoRedirect,
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar(LocalCookies())),
    )


def send(opener, url, method="GET", form=None, body=None, token=None, admin=None):
    data, headers = None, {}
    if admin is not None:
        headers["X-Admin-Token"] = admin
    if form is not None:
        data, method = urllib.parse.urlencode(form).encode(), "POST"
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=20) as response:
            return response.status, response.headers, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read().decode()


def expect(label: str, got: int, want: int) -> None:
    if got != want:
        raise SystemExit(f"FAIL: {label} (got {got}, want {want})")
    print(f"ok: {label}")


def admin_token(opener) -> str:
    status, _, text = send(
        opener,
        f"{KEYCLOAK}/realms/master/protocol/openid-connect/token",
        form={
            "client_id": "admin-cli",
            "grant_type": "password",
            "username": os.environ.get("KEYCLOAK_ADMIN_USER") or "admin",
            "password": os.environ["KEYCLOAK_ADMIN_PASSWORD"],
        },
    )
    expect("admin token", status, 200)
    return json.loads(text)["access_token"]


def login(email: str, password: str) -> str:
    opener = browser()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    query = urllib.parse.urlencode(
        {
            "client_id": "sales-agent-admin",
            "response_type": "code",
            "scope": "openid",
            "redirect_uri": REDIRECT,
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
    )
    url = f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/auth?{query}"
    status, headers, page = send(opener, url)
    expect("login page", status, 200)
    action = re.search(r'action="([^"]+)"', page)
    if action is None:
        raise SystemExit("FAIL: login form not found")
    status, headers, page = send(
        opener,
        html.unescape(action.group(1)),
        form={"username": email, "password": password},
    )
    location = headers.get("Location", "")
    if status != 302 or not location.startswith(REDIRECT):
        raise SystemExit(f"FAIL: login did not return a code (status {status})")
    code = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)["code"][0]
    status, _, text = send(
        opener,
        f"{KEYCLOAK}/realms/{REALM}/protocol/openid-connect/token",
        form={
            "grant_type": "authorization_code",
            "client_id": "sales-agent-admin",
            "code": code,
            "redirect_uri": REDIRECT,
            "code_verifier": verifier,
        },
    )
    expect("token exchange", status, 200)
    return json.loads(text)["access_token"]


def psql(sql: str) -> str:
    """Compose ke postgres container me ek sawaal. Sirf CI me chalta hai."""
    done = subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "app_user",
         "-d", "voice_sales_agent", "-Atc", sql],
        capture_output=True, text=True, check=True,
    )
    return done.stdout.strip()


def business_flow(opener, token: str, issuer: str, subject: str) -> None:
    """Asli token aur asli membership ke saath business endpoints (P3-1).

    Tenant platform admin banata hai, membership seedhe database me daalte hain
    (members API abhi nahi hai), phir sab kuch us user ke token se hota hai.
    """
    admin = os.environ["PLATFORM_ADMIN_TOKEN"]
    slug = f"biz-{secrets.token_hex(4)}"
    status, _, text = send(
        opener, f"{API}/tenants", method="POST",
        body={"slug": slug, "name": "Business Smoke"}, admin=admin,
    )
    expect("create tenant for the business smoke test", status, 201)
    tenant = str(uuid.UUID(json.loads(text)["id"]))
    user = str(uuid.UUID(subject))
    try:
        psql(
            "WITH u AS (INSERT INTO users (issuer, subject) VALUES "
            f"('{issuer}', '{user}') RETURNING id) "
            "INSERT INTO memberships (tenant_id, user_id, role_id, status) "
            f"SELECT '{tenant}', u.id, r.id, 'active' FROM u, roles r "
            "WHERE r.tenant_id IS NULL AND r.name = 'owner'"
        )
        at = f"{API}/tenants/{tenant}"
        status, _, _ = send(opener, f"{at}/business-profile", token=token)
        expect("business profile is not set yet", status, 404)
        status, _, _ = send(
            opener, f"{at}/business-profile", method="PUT", token=token,
            body={"display_name": "Smoke Shop", "timezone": "Europe/Dublin",
                  "currency": "EUR"},
        )
        expect("PUT business profile", status, 200)
        week = [
            {"day_of_week": day, "opens_at": "09:00", "closes_at": "17:00"}
            for day in range(5)
        ] + [{"day_of_week": day, "is_closed": True} for day in (5, 6)]
        status, _, _ = send(
            opener, f"{at}/business-hours", method="PUT", token=token,
            body={"days": week},
        )
        expect("PUT business hours", status, 200)
        status, _, text = send(
            opener, f"{at}/business-hours/status?at=2027-03-01T10:00:00Z", token=token
        )
        expect("GET business hours status", status, 200)
        if json.loads(text)["open"] is not True:
            raise SystemExit("FAIL: the shop should be open on Monday morning")
        print("ok: Monday 10:00 Dublin counts as open")
        status, _, text = send(
            opener, f"{at}/products", method="POST", token=token,
            body={"sku": "SMOKE-1", "name": "Smoke Thing", "status": "active",
                  "stock_quantity": 3},
        )
        expect("POST product", status, 201)
        product = json.loads(text)["id"]
        status, _, _ = send(
            opener, f"{at}/products", method="POST", token=token,
            body={"sku": "SMOKE-1", "name": "Again"},
        )
        expect("a duplicate sku is refused", status, 409)
        status, _, _ = send(
            opener, f"{at}/products/{product}/prices", method="POST", token=token,
            body={"amount": "19.99", "currency": "EUR"},
        )
        expect("POST price", status, 201)
        status, _, text = send(opener, f"{at}/products/{product}/price", token=token)
        expect("GET effective price", status, 200)
        if json.loads(text)["price"]["amount"] != "19.99":
            raise SystemExit("FAIL: the effective price did not come back")
        print("ok: the effective price comes from the database")
        status, _, text = send(opener, f"{at}/catalog", token=token)
        expect("GET catalog", status, 200)
        items = json.loads(text)["items"]
        if [item["kind"] for item in items] != ["product"]:
            raise SystemExit("FAIL: the catalog does not hold the new product")
        print("ok: the catalog holds the product with its price")
        status, _, _ = send(
            opener, f"{at}/products/{product}", method="DELETE", token=token
        )
        expect("products cannot be deleted", status, 405)
        status, _, _ = send(opener, f"{at}/catalog")
        expect("the catalog needs a token", status, 401)
        # Audit: har write ka apna record, usi tenant ke andar.
        actions = psql(
            "SELECT string_agg(action, ',' ORDER BY id) FROM audit_events "
            f"WHERE tenant_id = '{tenant}'"
        )
        want = ("tenant.create,business_profile.create,business_hours.update,"
                "product.create,price.create")
        if actions != want:
            raise SystemExit(f"FAIL: audit trail is {actions}")
        print("ok: every write left its audit row")
    finally:
        psql(f"DELETE FROM tenants WHERE id = '{tenant}'")
        psql(f"DELETE FROM users WHERE subject = '{user}'")


def main() -> None:
    opener = browser()
    admin = admin_token(opener)
    users = f"{KEYCLOAK}/admin/realms/{REALM}/users"
    email = f"smoke-{secrets.token_hex(6)}@example.test"
    password = secrets.token_urlsafe(24)
    status, headers, _ = send(
        opener,
        users,
        method="POST",
        token=admin,
        body={
            "username": email,
            "email": email,
            "enabled": True,
            "emailVerified": True,
            "firstName": "Smoke",
            "lastName": "Test",
            "credentials": [
                {"type": "password", "value": password, "temporary": False}
            ],
        },
    )
    expect("create temporary user", status, 201)
    user_url = headers["Location"]
    try:
        token = login(email, password)
        me = f"{API}/auth/me"
        status, _, text = send(opener, me, token=token)
        expect("GET /auth/me with a real Keycloak token", status, 200)
        if json.loads(text)["subject"] != user_url.rsplit("/", 1)[1]:
            raise SystemExit("FAIL: subject is not the Keycloak user id")
        print("ok: subject matches the Keycloak user")
        header, payload, signature = token.split(".")
        wrong = ("A" if signature[0] != "A" else "B") + signature[1:]
        status, _, _ = send(opener, me, token=f"{header}.{payload}.{wrong}")
        expect("GET /auth/me with a changed signature", status, 401)
        status, _, _ = send(opener, me)
        expect("GET /auth/me without a token", status, 401)
        # Token sahi hai, par user ki database me koi membership nahi.
        settings = f"{API}/tenants/{uuid.uuid4()}/settings"
        status, _, _ = send(opener, settings, token=token)
        expect("tenant settings for a user without a membership", status, 403)
        status, _, _ = send(opener, settings)
        expect("tenant settings without a token", status, 401)
        business_flow(opener, token, json.loads(text)["issuer"], json.loads(text)["subject"])
    finally:
        status, _, _ = send(
            opener, user_url, method="DELETE", token=admin_token(opener)
        )
        expect("delete temporary user", status, 204)


if __name__ == "__main__":
    main()
