"""first_owner aur keycloak_admin, bina asli Keycloak aur database ke."""

import argparse
import json
from collections.abc import Callable
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.ops import first_owner, realm_export
from app.ops.keycloak_admin import KeycloakAdmin, KeycloakAdminSettings, OpsError

ADMIN_PASSWORD = "keycloak-admin-password-for-tests"
TOKEN = "platform-token-for-tests-0123456789abcdef"
OWNER_PASSWORD = "owner-password-1"
Handler = Callable[[httpx.Request], httpx.Response]


def keycloak(handler: Handler) -> KeycloakAdmin:
    settings = KeycloakAdminSettings(
        keycloak_internal_url="http://kc.test/kc",
        keycloak_admin_password=SecretStr(ADMIN_PASSWORD),
    )
    return KeycloakAdmin(settings, httpx.Client(transport=httpx.MockTransport(handler)))


class FakeKeycloak:
    """Chhota Keycloak: users ki list, aur kaun si calls aayi."""

    def __init__(self) -> None:
        self.users: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.refuse_user = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "t"})
        assert request.headers["authorization"] == "Bearer t"
        if path.endswith("/users") and request.method == "GET":
            email = request.url.params["email"]
            return httpx.Response(
                200, json=[u for u in self.users if u["email"] == email]
            )
        if path.endswith("/users"):
            if self.refuse_user:
                return httpx.Response(400, json={"error": OWNER_PASSWORD})
            body = json.loads(request.content)
            self.users.append({"id": f"id-{len(self.users)}", "email": body["email"]})
            return httpx.Response(201)
        if path.endswith("/roles/mfa-required"):
            return httpx.Response(200, json={"id": "r", "name": "mfa-required"})
        if path.endswith("/role-mappings/realm"):
            return httpx.Response(204)
        if path.endswith("/partial-export"):
            return httpx.Response(200, json={"realm": "sales-agent"})
        return httpx.Response(404)


def api(existing: dict[str, Any] | None, create: int = 201) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-admin-token"] == TOKEN
        if request.method == "GET":
            if existing is None:
                return httpx.Response(404)
            return httpx.Response(200, json=existing)
        body = {"id": str(uuid4()), "status": "active"}
        return httpx.Response(create, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def settings() -> first_owner.FirstOwnerSettings:
    return first_owner.FirstOwnerSettings(
        api_internal_url="http://api.test",
        platform_admin_token=SecretStr(TOKEN),
        keycloak_issuer="https://demo.test/kc/realms/sales-agent",
    )


def arguments(**changes: Any) -> argparse.Namespace:
    values = {
        "slug": "demo",
        "name": "Demo",
        "email": "Me@Demo.test ",
        "additional_owner": False,
    }
    return argparse.Namespace(**(values | changes))


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Database ke do sawaal nakli; asli SQL integration test me hai."""
    state = SimpleNamespace(other_owner=False, grants=[])
    fake = SimpleNamespace(rollback=lambda: None)
    monkeypatch.setattr(first_owner, "Session", lambda _engine: nullcontext(fake))
    monkeypatch.setattr(
        first_owner, "other_owner_exists", lambda *_args: state.other_owner
    )

    def grant(_session: object, tenant: object, issuer: str, subject: str) -> bool:
        state.grants.append((issuer, subject))
        return True

    monkeypatch.setattr(first_owner, "grant_owner", grant)
    return state


def run(kc: FakeKeycloak, http: httpx.Client, **changes: Any) -> list[str]:
    return first_owner.run(
        arguments(**changes),
        settings(),
        http,
        keycloak(kc),
        None,  # pyright: ignore[reportArgumentType]
        lambda: OWNER_PASSWORD,
    )


def test_new_owner_gets_login_mfa_and_access(database: SimpleNamespace) -> None:
    kc = FakeKeycloak()
    lines = run(kc, api(None))
    assert lines[:4] == [
        "tenant demo: created",
        "login user: created",
        "authenticator app (MFA): required",
        "owner access: granted",
    ]
    assert kc.users[0]["email"] == "me@demo.test"
    assert database.grants == [("https://demo.test/kc/realms/sales-agent", "id-0")]
    text = "\n".join(lines)
    assert OWNER_PASSWORD not in text and TOKEN not in text


def test_existing_user_keeps_the_password(database: SimpleNamespace) -> None:
    kc = FakeKeycloak()
    kc.users.append({"id": "old", "email": "me@demo.test"})
    lines = run(kc, api({"id": str(uuid4()), "status": "active"}))
    assert "login user: exists, password not changed" in lines
    assert not any(call.endswith("POST /users") for call in kc.calls)
    assert database.grants[0][1] == "old"


def test_second_owner_needs_an_explicit_flag(database: SimpleNamespace) -> None:
    database.other_owner = True
    kc = FakeKeycloak()
    tenant = {"id": str(uuid4()), "status": "active"}
    with pytest.raises(OpsError, match="already has another owner"):
        run(kc, api(tenant))
    assert kc.users == [] and database.grants == []
    run(kc, api(tenant), additional_owner=True)
    assert len(database.grants) == 1


@pytest.mark.usefixtures("database")
def test_problems_stop_before_access_is_given() -> None:
    kc = FakeKeycloak()
    with pytest.raises(OpsError, match="not an email"):
        run(kc, api(None), email="nobody")
    with pytest.raises(OpsError, match="suspended"):
        run(kc, api({"id": str(uuid4()), "status": "suspended"}))
    with pytest.raises(OpsError, match="refused the tenant"):
        run(kc, api(None, create=422))
    kc.refuse_user = True
    with pytest.raises(OpsError, match="12 characters") as caught:
        run(kc, api(None))
    assert OWNER_PASSWORD not in str(caught.value)


@pytest.mark.usefixtures("database")
def test_short_password_never_reaches_keycloak() -> None:
    kc = FakeKeycloak()
    with pytest.raises(OpsError, match="at least 12"):
        first_owner.run(
            arguments(),
            settings(),
            api(None),
            keycloak(kc),
            None,  # pyright: ignore[reportArgumentType]
            lambda: "short",
        )
    assert kc.users == []


def test_password_is_asked_twice() -> None:
    answers = iter(["one-long-password", "one-long-password"])
    assert first_owner.ask_password(lambda _p: next(answers)) == "one-long-password"
    answers = iter(["one-long-password", "another-password"])
    with pytest.raises(OpsError, match="different"):
        first_owner.ask_password(lambda _p: next(answers))


def test_unreachable_servers_give_a_clear_reason() -> None:
    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret detail")

    with pytest.raises(OpsError, match="cannot be reached"):
        keycloak(down).find_user("a@b.test")
    http = httpx.Client(transport=httpx.MockTransport(down))
    with pytest.raises(OpsError, match="API cannot be reached"):
        first_owner.ensure_tenant(settings(), http, "demo", "Demo")


def test_wrong_admin_password_is_reported_without_showing_it() -> None:
    with pytest.raises(OpsError, match="refused the admin login") as caught:
        keycloak(lambda _r: httpx.Response(401)).find_user("a@b.test")
    assert ADMIN_PASSWORD not in str(caught.value)


def test_two_users_with_one_email_stop() -> None:
    kc = FakeKeycloak()
    kc.users = [{"id": i, "email": "a@b.test"} for i in ("1", "2")]
    with pytest.raises(OpsError, match="more than one"):
        keycloak(kc).find_user("a@b.test")


def test_missing_settings_and_errors_end_with_code_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KEYCLOAK_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("PLATFORM_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("KEYCLOAK_ISSUER", "https://demo.test/kc/realms/sales-agent")
    monkeypatch.setenv("POSTGRES_PASSWORD", "not-used-here")
    argv = ["--slug", "demo", "--name", "Demo", "--email", "nobody"]
    assert first_owner.main(argv) == 1
    captured = capsys.readouterr()
    assert captured.err == "stopped: this is not an email address\n"
    assert captured.out == ""


def test_realm_export_prints_json_or_a_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KEYCLOAK_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setattr(
        realm_export, "KeycloakAdmin", lambda _s: keycloak(FakeKeycloak())
    )
    assert realm_export.main() == 0
    assert json.loads(capsys.readouterr().out) == {"realm": "sales-agent"}
    monkeypatch.setattr(
        realm_export,
        "KeycloakAdmin",
        lambda _s: keycloak(lambda _r: httpx.Response(500)),
    )
    assert realm_export.main() == 1
    assert "realm export failed" in capsys.readouterr().err
