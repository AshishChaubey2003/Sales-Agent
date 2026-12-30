# ruff: noqa: E501, F811
"""R5-E3: internal conversation API + actor loader, asli Postgres (forced RLS) par.

INTEGRATION_DB=1 chahiye; sirf sandbox/CI database. LLM hamesha FakeProvider (koi
network ya paid call nahi). Auth: `require_user` override (JWT verify ke tests alag hain).
"""

import json
import logging
import os
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from app.auth.actor import ActorUnavailable, load_actor
from app.auth.authorization import TenantAccess
from app.auth.dependencies import require_user
from app.auth.tokens import AuthenticatedUser
from app.brain import consent
from app.brain.conversations import ConversationService
from app.brain.llm import FakeProvider
from app.brain.runtime import BrainRuntime
from app.brain.tools.handlers import build_registry
from app.brain.turn import TurnService
from app.cache.rate_limit import LimiterUnavailable, get_rate_limiter
from app.config import BootstrapSettings, Settings
from app.database import dependencies
from app.database.dependencies import get_settings
from app.database.session import build_database_url, build_runtime_database_url
from app.main import app
from tests.test_brain_effects_integration import (
    CAPTURE_CALL,
    CONTACT_TEXT,
    EMAIL,
    NAME,
    PII,
    keys,  # noqa: F401  (fixture)
    plan,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

ISSUER = "https://e3.invalid"
SLUGS = "('e3-a', 'e3-b')"
WIPE = (
    "lead_events", "leads", "consent_records", "handoff_events",
    "conversation_summaries", "messages", "idempotency_keys", "conversations",
    "audit_events",
)  # fmt: skip
CACHES = (
    dependencies.get_settings,
    dependencies.get_engine,
    dependencies.get_session_factory,
    dependencies.get_platform_session_factory,
)
ROLES = ("owner", "admin", "agent", "agent2")


# ---------------- fixtures -------------------------------------------------------------
@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    engine = create_engine(build_database_url(BootstrapSettings(_env_file=None)))  # pyright: ignore[reportCallIssue]
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime_engine() -> Iterator[Engine]:
    engine = create_engine(
        build_runtime_database_url(Settings(_env_file=None)),  # pyright: ignore[reportCallIssue]
        pool_size=8,
        max_overflow=0,
    )
    yield engine
    engine.dispose()


def _wipe(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        scope = f"tenant_id IN (SELECT id FROM tenants WHERE slug IN {SLUGS})"
        for table in WIPE:
            conn.exec_driver_sql(f"DELETE FROM {table} WHERE {scope}")  # noqa: S608
        conn.exec_driver_sql(f"DELETE FROM tenants WHERE slug IN {SLUGS}")
        conn.execute(text("DELETE FROM users WHERE issuer = :i"), {"i": ISSUER})


class World:
    def __init__(self) -> None:
        self.tenant: dict[str, UUID] = {}
        self.user: dict[str, UUID] = {}


@pytest.fixture
def world(superuser: Engine) -> Iterator[World]:
    for cache in CACHES:
        cache.cache_clear()
    _wipe(superuser)
    w = World()
    with superuser.begin() as conn:
        for slug in ("a", "b"):
            tenant = conn.execute(
                text("INSERT INTO tenants (slug, name) VALUES (:s, :s) RETURNING id"),
                {"s": f"e3-{slug}"},
            ).scalar_one()
            w.tenant[slug] = tenant
            conn.execute(
                text("INSERT INTO tenant_settings (tenant_id) VALUES (:t)"),
                {"t": tenant},
            )
            for role in ROLES:
                user = conn.execute(
                    text(
                        "INSERT INTO users (issuer, subject) VALUES (:i, :s) RETURNING id"
                    ),
                    {"i": ISSUER, "s": f"{slug}-{role}"},
                ).scalar_one()
                w.user[f"{slug}-{role}"] = user
                conn.execute(
                    text(
                        "INSERT INTO memberships (tenant_id, user_id, role_id, status) "
                        "SELECT :t, :u, id, 'active' FROM roles "
                        "WHERE tenant_id IS NULL AND name = :r"
                    ),
                    {"t": tenant, "u": user, "r": role.rstrip("2")},
                )
        # Ek bina membership ka user (kisi tenant me nahi).
        conn.execute(
            text("INSERT INTO users (issuer, subject) VALUES (:i, 'nobody')"),
            {"i": ISSUER},
        )
        t = w.tenant["a"]
        conn.execute(
            text(
                "INSERT INTO products (tenant_id, sku, name, description, status, availability_status, stock_quantity) "
                "VALUES (:t, 'CHAIR-1', 'Oak chair', 'Solid oak', 'active', 'in_stock', 5)"
            ),
            {"t": t},
        )
        conn.execute(
            text(
                "INSERT INTO business_profiles (tenant_id, display_name, timezone, currency) "
                "VALUES (:t, 'Shop A', 'Europe/Dublin', 'EUR')"
            ),
            {"t": t},
        )
        for day in range(7):
            conn.execute(
                text(
                    "INSERT INTO business_hours (tenant_id, day_of_week, opens_at, closes_at, is_closed) "
                    "VALUES (:t, :d, '09:00', '17:00', false)"
                ),
                {"t": t, "d": day},
            )
    yield w
    app.dependency_overrides.clear()
    _wipe(superuser)
    for cache in CACHES:
        cache.cache_clear()


def log_in(who: str) -> None:
    app.dependency_overrides[require_user] = lambda: AuthenticatedUser(ISSUER, who)


class Limiter:
    """Test limiter: hit() har baar retry-seconds (ya None) deta hai; hits ginta hai."""

    def __init__(self, retry: int | None = None, down: bool = False) -> None:
        self.retry, self.down, self.hits = retry, down, []

    def hit(self, scope: str, identity: str, limit: int) -> int | None:
        self.hits.append((scope, identity, limit))
        if self.down:
            raise LimiterUnavailable("down")
        return self.retry if scope == "user-messages" else None

    blocked = hit


class Api:
    def __init__(
        self,
        client: TestClient,
        runtime: BrainRuntime,
        provider: FakeProvider,
        world: World,
    ) -> None:
        self.http, self.rt, self.provider, self.world = client, runtime, provider, world

    def base(self, tenant: str = "a") -> str:
        return f"/tenants/{self.world.tenant[tenant]}/conversations"

    def create(self, tenant: str = "a") -> Any:
        return self.http.post(self.base(tenant))

    def send(
        self, cid: Any, content: str, key: UUID | None = None, tenant: str = "a"
    ) -> Any:
        return self.http.post(
            f"{self.base(tenant)}/{cid}/messages",
            json={"client_message_id": str(key or uuid4()), "content": content},
        )


@pytest.fixture
def api(
    world: World, runtime_engine: Engine, keys: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Api]:
    provider = FakeProvider()
    factory = lambda: Session(runtime_engine)  # noqa: E731
    registry = build_registry(factory)
    runtime = BrainRuntime(
        conversations=ConversationService(factory, keys),
        turns=TurnService(factory, keys, provider, registry),
        registry=registry,
        provider=provider,
        keys=keys,
    )
    app.state.brain_runtime = runtime
    limiter = Limiter()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    log_in("a-agent")
    with TestClient(app, raise_server_exceptions=False) as _unused:
        pass  # lifespan chala ke dekha (unconfigured -> None); ab hum runtime dobara set karte hain
    app.state.brain_runtime = runtime
    client = TestClient(app, raise_server_exceptions=False)  # no `with`: lifespan nahi
    out = Api(client, runtime, provider, world)
    out.limiter = limiter  # type: ignore[attr-defined]
    yield out
    runtime.close()
    app.state.brain_runtime = None


def sql(superuser: Engine, query: str, **params: Any) -> list[Any]:
    with superuser.begin() as conn:
        result = conn.execute(text(query), params)
        return list(result.all()) if result.returns_rows else []


def actions(superuser: Engine, t: UUID) -> list[str]:
    return [
        r[0]
        for r in sql(
            superuser,
            "SELECT action FROM audit_events WHERE tenant_id = :t ORDER BY id",
            t=t,
        )
    ]


# ---------------- actor loader ---------------------------------------------------------
def access(w: World, user: str, tenant: str = "a") -> TenantAccess:
    return TenantAccess(tenant_id=w.tenant[tenant], user_id=w.user[user])


def actor_session(runtime_engine: Engine) -> Session:
    return Session(runtime_engine)


def test_actor_has_exactly_the_roles_permissions(
    world: World, runtime_engine: Engine
) -> None:
    with Session(runtime_engine) as s:
        agent = load_actor(s, access(world, "a-agent"))
        owner = load_actor(s, access(world, "a-owner"))
    assert agent.user_id == world.user["a-agent"]
    assert {
        "sales_brain.chat",
        "conversations.read",
        "leads.capture",
    } <= agent.permissions
    assert "conversations.read_all" not in agent.permissions
    assert {"sales_brain.chat", "conversations.read_all"} <= owner.permissions


def test_actor_for_user_without_membership_or_in_other_tenant_is_refused(
    world: World, runtime_engine: Engine, superuser: Engine
) -> None:
    nobody = sql(superuser, "SELECT id FROM users WHERE subject = 'nobody'")[0][0]
    with Session(runtime_engine) as s, pytest.raises(ActorUnavailable):
        load_actor(s, TenantAccess(tenant_id=world.tenant["a"], user_id=nobody))
    with Session(runtime_engine) as s, pytest.raises(ActorUnavailable):
        # b-agent ke paas tenant a me koi haq nahi (cross-tenant)
        load_actor(
            s,
            TenantAccess(tenant_id=world.tenant["a"], user_id=world.user["b-agent"]),
        )
    with Session(runtime_engine) as s, pytest.raises(ActorUnavailable):
        # galat type = invalid auth context
        load_actor(s, {"tenant_id": world.tenant["a"]})  # type: ignore[arg-type]


def test_actor_reflects_permission_and_membership_changes_on_next_load(
    world: World, runtime_engine: Engine, superuser: Engine
) -> None:
    a = access(world, "a-agent")
    with Session(runtime_engine) as s:
        assert "leads.capture" in load_actor(s, a).permissions
    # role se permission hatao
    sql(
        superuser,
        "DELETE FROM role_permissions WHERE role_id = (SELECT id FROM roles WHERE tenant_id IS NULL AND name = 'agent') "
        "AND permission_id = (SELECT id FROM permissions WHERE code = 'leads.capture')",
    )
    try:
        with Session(runtime_engine) as s:
            assert "leads.capture" not in load_actor(s, a).permissions
    finally:
        sql(
            superuser,
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p WHERE r.tenant_id IS NULL AND r.name = 'agent' AND p.code = 'leads.capture'",
        )
    sql(
        superuser,
        "UPDATE memberships SET status = 'suspended' WHERE user_id = :u AND tenant_id = :t",
        u=a.user_id,
        t=a.tenant_id,
    )
    with Session(runtime_engine) as s, pytest.raises(ActorUnavailable):
        load_actor(s, a)


def test_actor_load_ignores_inactive_tenant(
    world: World, runtime_engine: Engine, superuser: Engine
) -> None:
    sql(
        superuser,
        "UPDATE tenants SET status = 'suspended' WHERE id = :t",
        t=world.tenant["a"],
    )
    with Session(runtime_engine) as s, pytest.raises(ActorUnavailable):
        load_actor(s, access(world, "a-agent"))


# ---------------- auth & authorization over HTTP ----------------------------------------
def test_unauthenticated_requests_are_refused(api: Api) -> None:
    app.dependency_overrides.pop(require_user)
    cid = uuid4()
    for response in (
        api.http.post(api.base()),
        api.http.get(api.base()),
        api.http.post(f"{api.base()}/{cid}/close"),
        api.http.post(
            f"{api.base()}/{cid}/messages",
            json={"client_message_id": str(uuid4()), "content": "hi"},
        ),
    ):
        assert response.status_code in (401, 503)
        assert "code" not in json.dumps(response.json())  # brain tak pahunche hi nahi


def test_user_without_membership_gets_403_everywhere(api: Api) -> None:
    log_in("nobody")
    assert api.create().status_code == 403
    assert api.http.get(api.base()).status_code == 403


def test_cross_tenant_access_is_forbidden_and_identity_cannot_be_forged(
    api: Api, world: World, superuser: Engine
) -> None:
    mine = api.create().json()["id"]
    # a-agent tenant b ke path par: koi membership nahi -> 403
    assert api.create("b").status_code == 403
    assert api.send(mine, "hi", tenant="b").status_code == 403
    # b-agent apne tenant me conversation banata hai; a ki conversation id b ke path par 404
    log_in("b-agent")
    assert api.http.post(f"{api.base('b')}/{mine}/close").status_code == 404
    # body me tenant/user nahi chalta (extra=forbid)
    r = api.http.post(
        f"{api.base('b')}/{mine}/messages",
        json={
            "client_message_id": str(uuid4()),
            "content": "hi",
            "tenant_id": str(world.tenant["a"]),
            "user_id": str(world.user["a-owner"]),
        },
    )
    assert r.status_code == 422
    # header bhi koi asar nahi karta
    r = api.http.post(api.base("b"), headers={"X-Tenant-ID": str(world.tenant["a"])})
    assert r.status_code == 201
    row = sql(
        superuser,
        "SELECT tenant_id, created_by_user_id FROM conversations WHERE id = :c",
        c=r.json()["id"],
    )[0]
    assert (
        row.tenant_id == world.tenant["b"]
        and row.created_by_user_id == world.user["b-agent"]
    )


def test_permission_changes_apply_on_the_next_request(
    api: Api, superuser: Engine
) -> None:
    assert api.create().status_code == 201
    sql(
        superuser,
        "DELETE FROM role_permissions WHERE role_id = (SELECT id FROM roles WHERE tenant_id IS NULL AND name = 'agent') "
        "AND permission_id = (SELECT id FROM permissions WHERE code = 'sales_brain.chat')",
    )
    try:
        assert api.create().status_code == 403
    finally:
        sql(
            superuser,
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p WHERE r.tenant_id IS NULL AND r.name = 'agent' AND p.code = 'sales_brain.chat'",
        )
    assert api.create().status_code == 201


# ---------------- conversation API ----------------------------------------------------
def test_create_returns_safe_fields_no_store_and_audit(
    api: Api, world: World, superuser: Engine
) -> None:
    r = api.create()
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {
        "id", "channel", "status", "stage", "message_count",
        "started_at", "last_activity_at", "ended_at", "created_by_me",
    }  # fmt: skip
    assert body["channel"] == "internal" and body["status"] == "active"
    assert body["message_count"] == 0 and body["created_by_me"] is True
    assert r.headers["Cache-Control"] == "no-store" and "X-Request-ID" in r.headers
    assert "conversation.create" in actions(superuser, world.tenant["a"])
    # body me extra field mana
    assert api.http.post(api.base(), json={"channel": "widget"}).status_code == 422


def test_list_shows_only_own_conversations_unless_read_all(
    api: Api, world: World
) -> None:
    mine = api.create().json()["id"]
    log_in("a-agent2")
    other = api.create().json()["id"]
    r = api.http.get(api.base())
    assert [i["id"] for i in r.json()["items"]] == [other]  # sirf apni
    assert r.headers["Cache-Control"] == "no-store"
    log_in("a-owner")  # read_all
    ids = {i["id"] for i in api.http.get(api.base()).json()["items"]}
    assert ids == {mine, other}
    flags = {
        i["id"]: i["created_by_me"] for i in api.http.get(api.base()).json()["items"]
    }
    assert flags == {mine: False, other: False}
    # tenant b ka kuch nahi dikhta
    log_in("b-agent")
    assert api.http.post(api.base("b")).status_code == 201
    log_in("a-owner")
    assert {i["id"] for i in api.http.get(api.base()).json()["items"]} == {mine, other}


def test_list_filters_paginates_and_validates(api: Api) -> None:
    ids = [api.create().json()["id"] for _ in range(3)]
    assert api.http.post(f"{api.base()}/{ids[0]}/close").status_code == 200
    closed = api.http.get(api.base(), params={"status": "closed"}).json()["items"]
    assert [i["id"] for i in closed] == [ids[0]] and closed[0]["status"] == "closed"
    page = api.http.get(api.base(), params={"limit": 2, "offset": 0}).json()
    assert len(page["items"]) == 2 and page["limit"] == 2
    rest = api.http.get(api.base(), params={"limit": 2, "offset": 2}).json()
    assert len(rest["items"]) == 1
    for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"status": "purged"}):
        assert api.http.get(api.base(), params=bad).status_code == 422


def test_list_needs_read_permission(api: Api, superuser: Engine) -> None:
    sql(
        superuser,
        "DELETE FROM role_permissions WHERE role_id = (SELECT id FROM roles WHERE tenant_id IS NULL AND name = 'agent') "
        "AND permission_id = (SELECT id FROM permissions WHERE code = 'conversations.read')",
    )
    try:
        assert api.http.get(api.base()).status_code == 403
    finally:
        sql(
            superuser,
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p WHERE r.tenant_id IS NULL AND r.name = 'agent' AND p.code = 'conversations.read'",
        )


def test_close_then_everything_about_it_is_409(
    api: Api, superuser: Engine, world: World
) -> None:
    cid = api.create().json()["id"]
    r = api.http.post(f"{api.base()}/{cid}/close")
    assert r.status_code == 200 and r.json()["status"] == "closed"
    assert r.json()["ended_at"] is not None
    again = api.http.post(f"{api.base()}/{cid}/close")
    assert (
        again.status_code == 409
        and again.json()["detail"]["code"] == "conversation_closed"
    )
    sent = api.send(cid, "hello")
    assert (
        sent.status_code == 409
        and sent.json()["detail"]["code"] == "conversation_closed"
    )
    assert "conversation.close" in actions(superuser, world.tenant["a"])


def test_not_found_and_foreign_conversation(api: Api) -> None:
    r = api.http.post(f"{api.base()}/{uuid4()}/close")
    assert r.status_code == 404 and r.json()["detail"] == {
        "code": "not_found", "message": "Conversation not found",
    }  # fmt: skip
    mine = api.create().json()["id"]
    log_in("a-agent2")  # doosre agent ki conversation: read_all nahi
    r = api.send(mine, "hi")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "forbidden"
    assert api.http.post(f"{api.base()}/{mine}/close").status_code == 403
    log_in("a-owner")  # read_all wala close kar sakta hai
    assert api.http.post(f"{api.base()}/{mine}/close").status_code == 200


def test_send_message_happy_path_and_response_shape(
    api: Api, superuser: Engine, world: World
) -> None:
    api.provider._script.append(plan("greet", "Hello! How can I help?"))  # type: ignore[attr-defined]
    cid = api.create().json()["id"]
    r = api.send(cid, "Hi there")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"customer_seq", "assistant_seq", "reply", "stage", "replayed"}
    assert (body["customer_seq"], body["assistant_seq"]) == (1, 2)
    assert body["reply"] == "Hello! How can I help?" and body["replayed"] is False
    assert r.headers["Cache-Control"] == "no-store"
    assert api.http.get(api.base()).json()["items"][0]["message_count"] == 2
    # message plaintext DB me nahi (sirf ciphertext)
    stored = sql(superuser, "SELECT * FROM messages WHERE conversation_id = :c", c=cid)
    assert stored and all(
        "Hi there" not in json.dumps(dict(m._mapping), default=str) for m in stored
    )


def test_idempotency_replay_and_mismatch(api: Api) -> None:
    api.provider._script.append(plan("greet", "Hello!"))  # type: ignore[attr-defined]
    cid = api.create().json()["id"]
    key = uuid4()
    first = api.send(cid, "Hi", key)
    calls = len(api.provider.requests)
    again = api.send(cid, "Hi", key)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["reply"] == first.json()["reply"]
    assert again.json()["assistant_seq"] == first.json()["assistant_seq"]
    assert len(api.provider.requests) == calls  # LLM dobara nahi chala
    bad = api.send(cid, "Different text", key)
    assert (
        bad.status_code == 409
        and bad.json()["detail"]["code"] == "idempotency_mismatch"
    )


def test_turn_in_progress_gives_409_with_retry_after(
    api: Api, superuser: Engine
) -> None:
    cid = api.create().json()["id"]
    sql(
        superuser,
        "UPDATE conversations SET turn_lease_id = :l, turn_lease_until = now() + interval '30 seconds' WHERE id = :c",
        l=uuid4(),
        c=cid,
    )
    r = api.send(cid, "hello")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "turn_in_progress"
    assert int(r.headers["Retry-After"]) >= 1
    closing = api.http.post(f"{api.base()}/{cid}/close")
    assert closing.status_code == 409 and "Retry-After" in closing.headers


def test_invalid_messages_are_422_before_any_work(api: Api) -> None:
    cid = api.create().json()["id"]
    path = f"{api.base()}/{cid}/messages"
    good = str(uuid4())
    cases: list[dict[str, Any]] = [
        {"client_message_id": good, "content": ""},
        {"client_message_id": good, "content": "x" * 4001},
        {"client_message_id": "not-a-uuid", "content": "hi"},
        {"content": "hi"},
        {"client_message_id": good},
        {"client_message_id": good, "content": "hi", "role": "system"},
    ]
    for payload in cases:
        assert api.http.post(path, json=payload).status_code == 422, payload
    ok = {"client_message_id": good, "content": "x" * 4000}
    api.provider._script.append(plan("other", "ok"))  # type: ignore[attr-defined]
    assert api.http.post(path, json=ok).status_code == 200  # 4000 theek
    # sirf whitespace: brain ka invalid_input -> 422 stable code
    r = api.http.post(path, json={"client_message_id": str(uuid4()), "content": "   "})
    assert r.status_code == 422
    assert len(api.provider.requests) == 1


def test_brain_not_configured_is_503_but_auth_still_comes_first(api: Api) -> None:
    app.state.brain_runtime = None
    r = api.create()
    assert r.status_code == 503
    assert r.json()["detail"] == {
        "code": "brain_not_configured",
        "message": "Sales brain is not configured",
    }
    assert api.http.get(api.base()).status_code == 503
    log_in("nobody")  # bina haq wale ko 403 (503 se pehle)
    assert api.create().status_code == 403
    app.state.brain_runtime = api.rt


def test_unexpected_error_is_a_generic_500_without_internals(
    api: Api, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("SELECT secret FROM leads WHERE email = 'x@y.z'")

    monkeypatch.setattr(api.rt.conversations, "create", boom)
    r = api.create()
    assert r.status_code == 500
    assert (
        "SELECT" not in r.text and "secret" not in r.text and "Traceback" not in r.text
    )


# ---------------- rate limiting -------------------------------------------------------
def test_message_rate_limit_gives_429_with_retry_after_before_llm(api: Api) -> None:
    cid = api.create().json()["id"]
    api.limiter.retry = 17  # type: ignore[attr-defined]
    r = api.send(cid, "hello")
    assert r.status_code == 429 and r.headers["Retry-After"] == "17"
    assert api.provider.requests == []
    scope, identity, limit = api.limiter.hits[-1]  # type: ignore[attr-defined]
    assert scope == "user-messages" and limit == get_settings().rate_limit_user_messages
    assert identity == f"{ISSUER}\0a-agent"  # per authenticated user
    # create/list par message wali hadd nahi lagti
    assert api.create().status_code == 201


def test_rate_limiter_down_follows_existing_user_policy_requests_continue(
    api: Api,
) -> None:
    api.provider._script.append(plan("greet", "Hello!"))  # type: ignore[attr-defined]
    cid = api.create().json()["id"]
    api.limiter.down = True  # type: ignore[attr-defined]
    assert api.send(cid, "hello").status_code == 200


# ---------------- privacy / security --------------------------------------------------
def test_no_message_text_or_pii_in_logs_errors_or_audit(
    api: Api, world: World, superuser: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api.provider._script.extend([plan("greet", "Hello!")])  # type: ignore[attr-defined]
    cid = api.create().json()["id"]
    secret_text = f"my number is +91 98765 43210 and mail {EMAIL} zebra-unique-phrase"
    r = api.send(cid, secret_text)
    assert r.status_code == 200
    bad = api.send(cid, secret_text, None, tenant="b")  # forbidden
    assert bad.status_code == 403
    blob = caplog.text + r.text + bad.text
    blob += json.dumps(
        sql(
            superuser,
            "SELECT detail FROM audit_events WHERE tenant_id = :t",
            t=world.tenant["a"],
        ),
        default=str,
    )
    for needle in ("zebra-unique-phrase", EMAIL, "98765", "9876543210"):
        assert needle not in blob


def test_responses_never_carry_keys_ciphertext_or_internal_ids(
    api: Api, world: World
) -> None:
    api.provider._script.append(plan("greet", "Hello!"))  # type: ignore[attr-defined]
    cid = api.create().json()["id"]
    texts = [
        api.send(cid, "Hi").text,
        api.http.get(api.base()).text,
        api.http.post(f"{api.base()}/{cid}/close").text,
    ]
    joined = " ".join(texts).lower()
    for word in (
        "ciphertext",
        "key_id",
        "blind",
        "tenant_id",
        "created_by_user_id",
        "turn_lease",
        "tool",
        "nonce",
    ):
        assert word not in joined
    assert (
        str(world.tenant["a"]) not in joined
        and str(world.user["a-agent"]) not in joined
    )


def test_db_connections_are_returned_after_requests(
    api: Api, runtime_engine: Engine
) -> None:
    api.provider._script.extend([plan("greet", "Hello!")])  # type: ignore[attr-defined]
    cid = api.create().json()["id"]
    api.send(cid, "Hi")
    api.send(
        cid, "Hi"
    )  # galat-jaisa replay nahi: naya key; script khatam -> fallback reply
    api.http.get(api.base())
    api.http.post(f"{api.base()}/{uuid4()}/close")
    assert runtime_engine.pool.checkedout() == 0  # type: ignore[attr-defined]
    engine = dependencies.get_engine()
    assert engine.pool.checkedout() == 0  # type: ignore[attr-defined]


# ---------------- full flow (sandbox PG + FakeProvider, no real Groq) ------------------
def test_full_staff_flow_catalog_hours_consent_capture_replay_close(
    api: Api, world: World, superuser: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    t = world.tenant["a"]
    api.provider._script.extend(  # type: ignore[attr-defined]
        [
            plan("greet", "Hello! How can I help?"),
            plan(
                "ask_catalog",
                "Let me look",
                [{"name": "search_catalog", "args": {"query": "oak chair"}}],
            ),
            plan("ask_catalog", "We have an Oak chair."),
            plan(
                "ask_catalog",
                "Checking",
                [{"name": "get_item_details", "args": {"ref": "product:CHAIR-1"}}],
            ),
            plan("ask_catalog", "It is solid oak."),
            plan(
                "ask_hours",
                "Checking hours",
                [{"name": "get_business_hours", "args": {}}],
            ),
            plan("ask_hours", "We are open 9 to 5."),
            plan("express_interest", "Great choice!"),
            plan("share_details", "Saving details", CAPTURE_CALL),
            plan("other", "Thanks, all set!"),
        ]
    )
    cid = api.create().json()["id"]

    def turn(text_: str, key: UUID | None = None) -> dict[str, Any]:
        r = api.send(cid, text_, key)
        assert r.status_code == 200, r.text
        return r.json()

    assert turn("Hello")["reply"] == "Hello! How can I help?"
    assert "Oak chair" in turn("do you have an oak chair?")["reply"]
    assert "oak" in turn("tell me more about it")["reply"].lower()
    assert "9" in turn("when are you open?")["reply"]
    # lead_capture stage: express_interest se consent prompt aata hai (ya SQL se stage)
    current = api.http.get(api.base()).json()["items"][0]["stage"]
    if current != "lead_capture":
        sql(
            superuser,
            "UPDATE conversations SET stage = 'lead_capture' WHERE id = :c",
            c=cid,
        )
    prompt = turn("I want the oak chair")
    assert prompt["reply"] == consent.CONSENT_TEXT
    grant = turn("Haan ji")
    assert grant["reply"] == consent.GRANT_REPLY
    key = uuid4()
    done = turn(CONTACT_TEXT, key)
    assert done["reply"] == consent.CAPTURED_REPLY and done["replayed"] is False
    assert not any(p.lower() in json.dumps(done).lower() for p in PII)

    leads = sql(
        superuser,
        "SELECT id, origin_conversation_id FROM leads WHERE tenant_id = :t",
        t=t,
    )
    assert len(leads) == 1 and str(leads[0].origin_conversation_id) == cid
    acts = actions(superuser, t)
    assert {"conversation.create", "consent.record", "lead.create"} <= set(acts)
    assert [
        e.event_type
        for e in sql(
            superuser,
            "SELECT event_type FROM lead_events WHERE lead_id = :l",
            l=leads[0].id,
        )
    ] == ["created"]

    llm_calls = len(api.provider.requests)
    replay = turn(CONTACT_TEXT, key)  # same idempotency key
    assert replay["replayed"] is True and replay["reply"] == done["reply"]
    assert len(api.provider.requests) == llm_calls
    assert (
        sql(superuser, "SELECT count(*) FROM leads WHERE tenant_id = :t", t=t)[0][0]
        == 1
    )

    # Capture ke baad ki turn: LLM ke input (system/user) me contact/naam kabhi nahi.
    api.provider._script.append(plan("other", "Anything else?"))  # type: ignore[attr-defined]
    turn("thanks")
    window = json.dumps(
        [m.content for m in api.provider.requests[-1].messages if m.role != "assistant"]
    )
    for needle in (EMAIL, "98765", NAME, "Ravi"):
        assert needle not in window, needle
        assert needle not in caplog.text, needle

    closed = api.http.post(f"{api.base()}/{cid}/close")
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    assert api.send(cid, "one more").status_code == 409


# ---------------- real Redis rate limit -------------------------------------------------
@pytest.mark.real_limiter
@pytest.mark.skipif(
    os.environ.get("INTEGRATION_REDIS") != "1",
    reason="needs a real Redis (set INTEGRATION_REDIS=1)",
)
def test_real_redis_limits_messages_per_user_and_not_across_users(api: Api) -> None:
    from app.cache.client import build_redis
    from app.cache.rate_limit import RateLimiter

    build_redis.cache_clear()
    redis = build_redis("localhost", int(os.environ.get("REDIS_PORT", "6379")))
    real = RateLimiter(redis)
    app.dependency_overrides[get_rate_limiter] = lambda: real
    small = Settings(_env_file=None, rate_limit_user_messages=2)  # pyright: ignore[reportCallIssue]
    app.dependency_overrides[get_settings] = lambda: small
    try:
        redis.flushdb()  # sirf sandbox/CI ka disposable Redis; purani window se takrao nahi
        api.provider._script.extend([plan("greet", "a"), plan("greet", "b")])  # type: ignore[attr-defined]
        cid = api.create().json()["id"]
        assert api.send(cid, "one").status_code == 200
        assert api.send(cid, "two").status_code == 200
        third = api.send(cid, "three")
        assert third.status_code == 429 and int(third.headers["Retry-After"]) >= 1
        assert len(api.provider.requests) == 2  # teesri par LLM nahi chala
        log_in("a-owner")  # doosra user alag bucket
        mine = api.create().json()["id"]
        api.provider._script.append(plan("greet", "c"))  # type: ignore[attr-defined]
        assert api.send(mine, "hello").status_code == 200
    finally:
        app.dependency_overrides.pop(get_settings, None)
        build_redis.cache_clear()
