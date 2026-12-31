"""CI only: a real owner logs in through the public address, like a browser does.

    python3 scripts/prod_login_smoke.py HOST IP EMAIL STATE_FILE setup|again

`setup`: first login (password, authenticator app, name), then allows HOST for the chat
and stores the tenant's public chat key. `again`: a later login with the saved
authenticator secret, for example after a restore. Standard library only.
The password comes from OWNER_PASSWORD; secrets are never printed.
"""

import base64
import hashlib
import hmac
import html
import http.client
import http.cookiejar
import json
import os
import re
import secrets
import socket
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOST, IP, EMAIL, STATE, MODE = sys.argv[1:6]
BASE = f"https://{HOST}"
REDIRECT = f"{BASE}/admin/"
REALM = f"{BASE}/kc/realms/sales-agent/protocol/openid-connect"


class Connection(http.client.HTTPSConnection):
    def connect(self) -> None:
        raw = socket.create_connection((IP, 443), timeout=30)
        self.sock = CONTEXT.wrap_socket(raw, server_hostname=HOST)


class Handler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(Connection, req)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


CONTEXT = ssl.create_default_context()  # CI certificate is Caddy's own test one
CONTEXT.check_hostname = False
CONTEXT.verify_mode = ssl.CERT_NONE


def fail(message: str) -> SystemExit:
    return SystemExit(f"FAIL: {message}")


def expect(what: str, got: object, want: object) -> None:
    if got != want:
        raise fail(f"{what}: got {got}, want {want}")
    print(f"ok: {what}")


def send(opener, url, *, method=None, form=None, body=None, token=None, headers=None):
    data = None
    extra = dict(headers or {})
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    if body is not None:
        data = json.dumps(body).encode()
        extra["Content-Type"] = "application/json"
    if token is not None:
        extra["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=extra, method=method)
    try:
        with opener.open(request) as reply:
            return reply.status, reply.headers, reply.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read().decode()


def one_time_code(secret: str) -> str:
    counter = struct.pack(">Q", int(time.time()) // 30)
    digest = hmac.new(secret.encode(), counter, hashlib.sha1).digest()
    offset = digest[-1] & 15
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1000000:06d}"


def form_action(page: str) -> str:
    match = re.search(r'<form[^>]*action="([^"]+)"', page)
    if match is None:
        raise fail("no form on the login page")
    action = html.unescape(match[1])
    if not action.startswith(f"{BASE}/kc/realms/sales-agent/"):
        raise fail("the login form does not post to the public address")
    return action


def login(opener, state: dict) -> str:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    query = {
        "client_id": "sales-agent-admin",
        "redirect_uri": REDIRECT,
        "response_type": "code",
        "scope": "openid",
        "state": "x",
        "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
    }
    wrong = query | {"redirect_uri": "http://localhost:5173/"}
    status, _, _ = send(opener, f"{REALM}/auth?{urllib.parse.urlencode(wrong)}")
    expect("the development address is not accepted for a login", status, 400)

    status, headers, page = send(
        opener, f"{REALM}/auth?{urllib.parse.urlencode(query)}"
    )
    steps = []
    for _ in range(8):
        if status in (302, 303):
            target = headers["Location"]
            if target.startswith(REDIRECT):
                break
            status, headers, page = send(opener, target)
            continue
        if 'name="totpSecret"' in page:
            steps.append("set up authenticator")
            state["totp"] = html.unescape(
                re.search(r'name="totpSecret"[^>]*value="([^"]+)"', page)[1]
            )
            form = {
                "totpSecret": state["totp"],
                "totp": one_time_code(state["totp"]),
                "userLabel": "ci",
            }
        elif 'name="otp"' in page:
            steps.append("authenticator code")
            form = {"otp": one_time_code(state["totp"])}
        elif 'name="firstName"' in page:
            steps.append("name")
            form = {
                "username": EMAIL,
                "email": EMAIL,
                "firstName": "Demo",
                "lastName": "Owner",
            }
        elif 'name="password"' in page:
            steps.append("password")
            form = {"username": EMAIL, "password": os.environ["OWNER_PASSWORD"]}
        else:
            raise fail(f"unexpected page after {steps}")
        status, headers, page = send(opener, form_action(page), form=form)
    else:
        raise fail(f"login did not finish: {steps}")
    print(f"ok: login steps: {', '.join(steps)}")
    wanted = "set up authenticator" if MODE == "setup" else "authenticator code"
    expect(f"login asks for: {wanted}", wanted in steps, True)

    code = urllib.parse.parse_qs(urllib.parse.urlparse(headers["Location"]).query)
    status, _, text = send(
        opener,
        f"{REALM}/token",
        form={
            "grant_type": "authorization_code",
            "client_id": "sales-agent-admin",
            "code": code["code"][0],
            "redirect_uri": REDIRECT,
            "code_verifier": verifier,
        },
    )
    expect("code is exchanged for a token", status, 200)
    return json.loads(text)["access_token"]


def main() -> None:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        Handler(),
        NoRedirect,
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    path = Path(STATE)
    state = json.loads(path.read_text(encoding="utf-8"))
    token = login(opener, state)
    tenant = f"{BASE}/api/tenants/{state['tenant']}"

    status, _, _ = send(opener, f"{BASE}/api/auth/me", token=token)
    expect("the API accepts the token", status, 200)
    status, _, _ = send(opener, f"{tenant}/stats", token=token)
    expect("the owner sees the own company", status, 200)
    other = f"{BASE}/api/tenants/{state['other_tenant']}"
    status, _, _ = send(opener, f"{other}/stats", token=token)
    expect("the owner does not see another company", status, 403)
    status, _, _ = send(
        opener,
        f"{BASE}/api/tenants",
        token=token,
        headers={"X-Admin-Token": os.environ["PLATFORM_ADMIN_TOKEN"]},
    )
    expect("even the correct platform token does not work from outside", status, 404)

    if MODE == "setup":
        status, _, text = send(
            opener,
            f"{tenant}/widget",
            method="PUT",
            token=token,
            body={"allowed_origins": [BASE], "enabled": True},
        )
        expect("the owner creates the chat key", status, 200)
        state["chat_key"] = json.loads(text)["public_key"]
    else:
        status, _, text = send(opener, f"{tenant}/widget", token=token)
        expect(
            "the chat key is unchanged",
            json.loads(text)["public_key"],
            state["chat_key"],
        )
    path.write_text(json.dumps(state), encoding="utf-8")


main()
