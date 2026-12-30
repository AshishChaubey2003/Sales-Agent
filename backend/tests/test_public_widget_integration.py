# ruff: noqa: E501, F811
"""P8 PR1: visitor widget API + admin console, asli Postgres (forced RLS) par.

INTEGRATION_DB=1 chahiye; sirf sandbox/CI database. LLM hamesha FakeProvider.
"""

import os
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine

from app.brain import consent
from app.config import Settings
from app.database.dependencies import get_settings
from app.main import app
from tests.test_brain_effects_integration import (
    CAPTURE_CALL,
    CONTACT_TEXT,
    EMAIL,
    NAME,
    keys,  # noqa: F401  (fixture)
    plan,
)
from tests.test_conversations_api_integration import (
    Api,
    api,  # noqa: F401  (fixture)
    log_in,
    runtime_engine,  # noqa: F401  (fixture)
    sql,
    superuser,  # noqa: F401  (fixture)
    world,  # noqa: F401  (fixture)
)

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

ORIGIN = "https://shop.example.com"
SECRET = "v" * 48


@pytest.fixture
def pub(api: Api) -> Iterator["Pub"]:  # noqa: F811
    settings = Settings(_env_file=None, visitor_token_secret=SECRET)  # pyright: ignore[reportCallIssue]
    app.dependency_overrides[get_settings] = lambda: settings
    yield Pub(api)
    app.dependency_overrides.pop(get_settings, None)


class Pub:
    def __init__(self, api: Api) -> None:
        self.api = api
        self.http = api.http
        self.w = api.world

    def admin(self, who: str) -> None:
        log_in(who)

    def configure(self, tenant: str = "a", **body: Any) -> dict[str, Any]:
        self.admin(f"{tenant}-owner")
        r = self.http.put(
            f"/tenants/{self.w.tenant[tenant]}/widget",
            json={"rotate": True, "allowed_origins": [ORIGIN], "enabled": True, **body},
        )
        assert r.status_code == 200, r.text
        return r.json()

    def session(self, key: str, tenant: str = "a", origin: str | None = ORIGIN) -> Any:
        headers = {"Origin": origin} if origin else {}
        return self.http.post(
            "/public/v1/sessions",
            json={"tenant_id": str(self.w.tenant[tenant]), "public_key": key},
            headers=headers,
        )

    def visitor(self, tenant: str = "a") -> dict[str, str]:
        key = self.configure(tenant)["public_key"]
        r = self.session(key, tenant)
        assert r.status_code == 201, r.text
        return {"Authorization": f"Bearer {r.json()['token']}", "Origin": ORIGIN}

    def call(self, method: str, path: str, headers: dict[str, str], **kw: Any) -> Any:
        return self.http.request(method, f"/public/v1{path}", headers=headers, **kw)

    def say(
        self, h: dict[str, str], cid: str, text_: str, key: UUID | None = None
    ) -> Any:
        return self.call(
            "POST",
            f"/conversations/{cid}/messages",
            h,
            json={"client_message_id": str(key or uuid4()), "content": text_},
        )


def script(p: Pub, *items: str) -> None:
    p.api.provider._script.extend(items)  # type: ignore[attr-defined]


# ---------------- widget key management -----------------------------------------------
def test_widget_key_needs_permission_and_stays_in_tenant(pub: Pub) -> None:
    a = pub.w.tenant["a"]
    pub.admin("a-agent")
    assert pub.http.get(f"/tenants/{a}/widget").status_code == 403
    assert (
        pub.http.put(f"/tenants/{a}/widget", json={"rotate": True}).status_code == 403
    )
    cfg = pub.configure()
    assert (
        cfg["configured"]
        and len(cfg["public_key"]) >= 32
        and cfg["allowed_origins"] == [ORIGIN]
    )
    # doosre tenant ka owner a ka key nahi dekh sakta
    pub.admin("b-owner")
    assert pub.http.get(f"/tenants/{a}/widget").status_code == 403
    b_view = pub.http.get(f"/tenants/{pub.w.tenant['b']}/widget").json()
    assert b_view == {
        "configured": False,
        "public_key": None,
        "allowed_origins": [],
        "enabled": False,
    }


def test_widget_key_validation_rotation_and_audit(pub: Pub, superuser: Engine) -> None:
    first = pub.configure()
    again = pub.http.put(
        f"/tenants/{pub.w.tenant['a']}/widget",
        json={"allowed_origins": [ORIGIN + "/", ORIGIN, "HTTP://Localhost:3000"]},
    ).json()
    assert again["public_key"] == first["public_key"]  # rotate nahi mangi
    assert again["allowed_origins"] == [ORIGIN, "http://localhost:3000"]
    for bad in (["not-an-origin"], ["https://a.com/path"], [ORIGIN] * 0 + ["x"] * 21):
        r = pub.http.put(
            f"/tenants/{pub.w.tenant['a']}/widget", json={"allowed_origins": bad}
        )
        assert r.status_code == 422
    assert (
        pub.http.put(
            f"/tenants/{pub.w.tenant['a']}/widget", json={"bogus": 1}
        ).status_code
        == 422
    )
    rotated = pub.configure()
    assert rotated["public_key"] != first["public_key"]
    acts = [
        r[0]
        for r in sql(
            superuser,
            "SELECT action FROM audit_events WHERE tenant_id = :t",
            t=pub.w.tenant["a"],
        )
    ]
    assert acts.count("widget_key.update") >= 3


# ---------------- sessions ------------------------------------------------------------
def test_session_refusals_are_all_identical(pub: Pub) -> None:
    key = pub.configure()["public_key"]
    cases = [
        pub.session("x" * 43),  # galat key
        pub.session(key, origin=None),  # origin nahi
        pub.session(key, origin="https://evil.example.com"),
        pub.session(key, origin=ORIGIN + ".evil.io"),
        pub.session(key, tenant="b"),  # a ka key b ke tenant id par
    ]
    assert {(r.status_code, r.json()["detail"]) for r in cases} == {
        (403, "Access denied")
    }
    assert pub.session(key).status_code == 201
    pub.configure(enabled=False)
    assert pub.session(key).status_code == 403
    assert (
        pub.http.post(
            "/public/v1/sessions",
            json={"tenant_id": str(uuid4()), "public_key": key},
            headers={"Origin": ORIGIN},
        ).status_code
        == 403
    )
    assert (
        pub.http.post(
            "/public/v1/sessions",
            json={"tenant_id": str(uuid4()), "public_key": "short"},
        ).status_code
        == 422
    )


def test_session_503_when_secret_unset_and_rate_limited(pub: Pub) -> None:
    key = pub.configure()["public_key"]
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert pub.session(key).status_code == 503
    configured = Settings(_env_file=None, visitor_token_secret=SECRET)  # pyright: ignore[reportCallIssue]
    app.dependency_overrides[get_settings] = lambda: configured
    pub.api.limiter.retry = 7  # type: ignore[attr-defined]
    pub.api.limiter.hit = lambda scope, identity, limit: 7  # type: ignore[attr-defined,method-assign]
    r = pub.session(key)
    assert r.status_code == 429 and r.headers["Retry-After"] == "7"


# ---------------- visitor conversation flow -------------------------------------------
def test_visitor_chat_history_and_ownership(pub: Pub, superuser: Engine) -> None:
    h = pub.visitor()
    other = pub.visitor()  # doosra visitor, usi tenant me
    cid = pub.call("POST", "/conversations", h).json()["id"]
    script(pub, plan("greet", "Namaste!"))
    r = pub.say(h, cid, "Hello")
    assert r.status_code == 200 and r.json()["reply"] == "Namaste!"
    got = pub.call("GET", f"/conversations/{cid}", h).json()
    assert [(m["role"], m["content"]) for m in got["messages"]][:2] == [
        ("customer", "Hello"),
        ("assistant", "Namaste!"),
    ]
    assert got["status"] == "active"
    # doosre visitor ko wahi conversation dikhti nahi
    for method, path, kw in (
        ("GET", f"/conversations/{cid}", {}),
        ("POST", f"/conversations/{cid}/handoff", {}),
        ("POST", f"/conversations/{cid}/close", {}),
    ):
        assert pub.call(method, path, other, **kw).status_code == 404
    assert pub.say(other, cid, "hi").status_code == 404
    # visitor ke paas staff haq nahi: staff routes par token chalta hi nahi
    t = pub.w.tenant["a"]
    app_overrides = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    try:
        for path in (
            f"/tenants/{t}/conversations",
            f"/tenants/{t}/leads",
            f"/tenants/{t}/handoffs",
            f"/tenants/{t}/stats",
        ):
            assert pub.http.get(
                path, headers={"Authorization": h["Authorization"]}
            ).status_code in (401, 403, 503)
    finally:
        app.dependency_overrides.update(app_overrides)
    rows = sql(
        superuser, "SELECT created_by_user_id FROM conversations WHERE id = :c", c=cid
    )
    assert rows[0][0] is not None
    assert (
        pub.call("POST", f"/conversations/{cid}/close", h).json()["status"] == "closed"
    )
    assert pub.say(h, cid, "again").status_code in (409, 410, 422, 400)


def test_token_and_request_checks(pub: Pub) -> None:
    h = pub.visitor()
    assert pub.call("POST", "/conversations", {"Origin": ORIGIN}).status_code == 401
    tampered = {**h, "Authorization": h["Authorization"][:-3] + "AAA"}
    assert pub.call("POST", "/conversations", tampered).status_code == 401
    assert (
        pub.call(
            "POST", "/conversations", {**h, "Origin": "https://evil.example.com"}
        ).status_code
        == 403
    )
    no_origin = {
        "Authorization": h["Authorization"]
    }  # server-side client (origin nahi)
    assert pub.call("POST", "/conversations", no_origin).status_code == 201
    # key rotate/disable hote hi purana token bhi rukta hai
    pub.configure(enabled=False)
    assert pub.call("POST", "/conversations", h).status_code == 403
    # preflight bina auth ke
    pre = pub.http.options(
        "/public/v1/conversations",
        headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"},
    )
    assert pre.status_code == 204


def test_token_cannot_cross_tenants(pub: Pub) -> None:
    ha = pub.visitor("a")
    hb = pub.visitor("b")
    cid_a = pub.call("POST", "/conversations", ha).json()["id"]
    assert pub.call("GET", f"/conversations/{cid_a}", hb).status_code == 404
    assert pub.say(hb, cid_a, "x").status_code == 404


def test_handoff_visible_to_staff_and_workflow(pub: Pub, superuser: Engine) -> None:
    h = pub.visitor()
    cid = pub.call("POST", "/conversations", h).json()["id"]
    r = pub.call("POST", f"/conversations/{cid}/handoff", h)
    assert r.status_code == 200 and r.json()["status"] == "handed_off"
    assert pub.say(h, cid, "hello?").status_code != 200  # handed-off par AI nahi bolta
    t = pub.w.tenant["a"]
    pub.admin("a-agent")  # agent ke paas read_all nahi
    assert pub.http.get(f"/tenants/{t}/handoffs").status_code == 403
    pub.admin("a-owner")
    items = pub.http.get(f"/tenants/{t}/handoffs", params={"status": "open"}).json()[
        "items"
    ]
    assert (
        len(items) == 1
        and items[0]["reason"] == "customer_request"
        and items[0]["conversation_id"] == cid
    )
    hid = items[0]["id"]
    assert (
        pub.http.get(f"/tenants/{t}/handoffs", params={"status": "bogus"}).status_code
        == 422
    )
    pub.admin("b-owner")
    assert pub.http.get(f"/tenants/{pub.w.tenant['b']}/handoffs").json()["items"] == []
    # doosre tenant ka owner a ka handoff nahi chhoo sakta
    assert pub.http.post(f"/tenants/{t}/handoffs/{hid}/acknowledge").status_code == 403
    pub.admin("a-owner")
    assert (
        pub.http.post(f"/tenants/{t}/handoffs/{uuid4()}/acknowledge").status_code == 409
    )
    ack = pub.http.post(f"/tenants/{t}/handoffs/{hid}/acknowledge").json()
    assert ack["status"] == "acknowledged" and ack["acknowledged_at"]
    assert pub.http.post(f"/tenants/{t}/handoffs/{hid}/acknowledge").status_code == 409
    done = pub.http.post(f"/tenants/{t}/handoffs/{hid}/resolve").json()
    assert done["status"] == "resolved" and done["resolved_at"]
    assert pub.http.post(f"/tenants/{t}/handoffs/{hid}/resolve").status_code == 409
    stats = pub.http.get(f"/tenants/{t}/stats").json()
    assert stats["conversations_handed_off"] == 1 and stats["handoffs_open"] == 0
    acts = [
        r[0]
        for r in sql(
            superuser, "SELECT action FROM audit_events WHERE tenant_id = :t", t=t
        )
    ]
    assert {"conversation.handoff", "handoff.acknowledge", "handoff.resolve"} <= set(
        acts
    )
    # handoff dubara nahi
    assert pub.call("POST", f"/conversations/{cid}/handoff", h).status_code in (
        409,
        422,
    )


def test_lead_via_widget_masked_list_and_audited_reveal(
    pub: Pub, superuser: Engine
) -> None:
    h = pub.visitor()
    cid = pub.call("POST", "/conversations", h).json()["id"]
    script(
        pub,
        plan("greet", "Hi"),
        plan("express_interest", "Great"),
        plan("share_details", "Saving", CAPTURE_CALL),
    )
    assert pub.say(h, cid, "Hello").status_code == 200
    sql(
        superuser,
        "UPDATE conversations SET stage = 'lead_capture' WHERE id = :c",
        c=cid,
    )
    assert (
        pub.say(h, cid, "I want the oak chair").json()["reply"] == consent.CONSENT_TEXT
    )
    assert pub.say(h, cid, "Haan ji").json()["reply"] == consent.GRANT_REPLY
    done = pub.say(h, cid, CONTACT_TEXT).json()
    assert done["reply"] == consent.CAPTURED_REPLY
    t = pub.w.tenant["a"]
    pub.admin("a-agent")  # leads.read hai, leads.manage nahi
    listing = pub.http.get(f"/tenants/{t}/leads")
    assert listing.status_code == 200
    item = listing.json()["items"][0]
    assert EMAIL not in listing.text and NAME not in listing.text
    assert (
        item["email"].startswith("r***@")
        and item["phone"].startswith("*** ")
        and item["name"] == "R***"
    )
    assert pub.http.get(f"/tenants/{t}/leads/{item['id']}").status_code == 403
    pub.admin("a-owner")
    full = pub.http.get(f"/tenants/{t}/leads/{item['id']}").json()
    assert (full["name"], full["email"]) == (NAME, EMAIL) and full[
        "conversation_id"
    ] == cid
    assert "ciphertext" not in str(full) and "blind" not in str(full)
    assert pub.http.get(f"/tenants/{t}/leads/{uuid4()}").status_code == 404
    pub.admin("b-owner")  # doosra tenant
    assert pub.http.get(f"/tenants/{pub.w.tenant['b']}/leads").json()["items"] == []
    assert (
        pub.http.get(f"/tenants/{pub.w.tenant['b']}/leads/{item['id']}").status_code
        == 404
    )
    assert pub.http.get(f"/tenants/{t}/leads").status_code == 403
    acts = [
        r[0]
        for r in sql(
            superuser, "SELECT action FROM audit_events WHERE tenant_id = :t", t=t
        )
    ]
    assert "lead.reveal" in acts
    # staff transcript: owner ko poora, agent ko redacted
    pub.admin("a-owner")
    detail = pub.http.get(f"/tenants/{t}/conversations/{cid}")
    assert detail.status_code == 200 and detail.json()["redacted"] is False
    assert any(m["content"] for m in detail.json()["messages"])
    pub.admin("a-agent")
    other = pub.http.get(f"/tenants/{t}/conversations/{cid}")
    assert other.status_code in (403, 404) or other.json()["redacted"] is True
    stats = None
    pub.admin("a-owner")
    stats = pub.http.get(f"/tenants/{t}/stats").json()
    assert (
        stats["leads_total"] == 1
        and stats["conversations_total"] == 1
        and stats["messages_total"] >= 3
    )


def test_message_caps_use_visitor_and_tenant_buckets(pub: Pub) -> None:
    h = pub.visitor()
    cid = pub.call("POST", "/conversations", h).json()["id"]
    script(pub, plan("greet", "ok"))
    pub.say(h, cid, "hi")
    scopes = {s for s, _i, _l in pub.api.limiter.hits}  # type: ignore[attr-defined]
    assert {"visitor-requests", "visitor-messages", "visitor-tenant-messages"} <= scopes
