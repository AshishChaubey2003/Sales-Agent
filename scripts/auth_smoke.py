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


def send(opener, url, method="GET", form=None, body=None, token=None):
    data, headers = None, {}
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
    finally:
        status, _, _ = send(
            opener, user_url, method="DELETE", token=admin_token(opener)
        )
        expect("delete temporary user", status, 204)


if __name__ == "__main__":
    main()
