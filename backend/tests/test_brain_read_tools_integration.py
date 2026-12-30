"""R5-E1 read tools asli Postgres par, `app_runtime` role se (forced RLS ke saath).

INTEGRATION_DB=1 chahiye; sirf sandbox/CI database, owner ki kabhi nahi. Tools registry
ke raaste chalte hain (wahi tenant transaction + statement_timeout jo production me).
"""

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from app.brain.stages import Stage
from app.brain.state import TurnState
from app.brain.tools import ToolCall, ToolErrorKind, ToolRegistry
from app.brain.tools import handlers as h
from app.business import queries as q
from app.config import BootstrapSettings, Settings
from app.database.session import build_database_url, build_runtime_database_url

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

SLUGS = "('p5e1-a', 'p5e1-b')"
PERMS = frozenset({"business.read"})
WIPE = ("product_prices", "products", "services", "business_hours", "business_profiles")


def _wipe(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        scope = f"tenant_id IN (SELECT id FROM tenants WHERE slug IN {SLUGS})"
        for table in WIPE:
            conn.exec_driver_sql(f"DELETE FROM {table} WHERE {scope}")  # noqa: S608
        conn.exec_driver_sql(f"DELETE FROM tenants WHERE slug IN {SLUGS}")


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    engine = create_engine(build_database_url(BootstrapSettings(_env_file=None)))  # pyright: ignore[reportCallIssue]
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime() -> Iterator[Engine]:
    engine = create_engine(
        build_runtime_database_url(Settings(_env_file=None)),  # pyright: ignore[reportCallIssue]
        pool_size=1,
        max_overflow=0,
    )
    yield engine
    engine.dispose()


def _product(
    conn: Any,
    tenant: UUID,
    sku: str,
    name: str,
    *,
    status: str = "active",
    availability: str = "in_stock",
    stock: int | None = None,
    description: str | None = None,
) -> UUID:
    return conn.execute(
        text(
            "INSERT INTO products (tenant_id, sku, name, description, status, "
            "availability_status, stock_quantity) "
            "VALUES (:t, :s, :n, :d, :st, :a, :q) RETURNING id"
        ),
        {
            "t": tenant,
            "s": sku,
            "n": name,
            "d": description,
            "st": status,
            "a": availability,
            "q": stock,
        },
    ).scalar_one()


def _price(
    conn: Any,
    tenant: UUID,
    product: UUID,
    amount: str,
    kind: str,
    start: timedelta,
    end: timedelta | None,
) -> None:
    now = datetime.now(UTC)
    conn.execute(
        text(
            "INSERT INTO product_prices (tenant_id, product_id, amount, currency, "
            "price_type, valid_from, valid_to) VALUES (:t, :p, :a, 'EUR', :k, :f, :v)"
        ),
        {
            "t": tenant,
            "p": product,
            "a": amount,
            "k": kind,
            "f": now + start,
            "v": None if end is None else now + end,
        },
    )


@pytest.fixture
def tenants(superuser: Engine) -> Iterator[dict[str, UUID]]:
    _wipe(superuser)
    with superuser.begin() as conn:
        rows = conn.execute(
            text(
                "INSERT INTO tenants (slug, name) VALUES ('p5e1-a', 'A'), "
                "('p5e1-b', 'B') RETURNING slug, id"
            )
        ).all()
        ids = {slug.split("-")[1]: tid for slug, tid in rows}
        a, b = ids["a"], ids["b"]
        chair = _product(conn, a, "CHAIR-1", "Oak chair", stock=5, description="Solid")
        _price(conn, a, chair, "100.00", "list", -timedelta(days=30), None)
        _price(
            conn, a, chair, "80.00", "discount", -timedelta(days=1), timedelta(days=1)
        )
        expired = _product(conn, a, "EXP-1", "Expired deal")
        _price(conn, a, expired, "50.00", "list", -timedelta(days=30), None)
        _price(
            conn,
            a,
            expired,
            "10.00",
            "discount",
            -timedelta(days=10),
            -timedelta(days=5),
        )
        future = _product(conn, a, "FUT-1", "Future price")
        _price(conn, a, future, "70.00", "list", timedelta(days=10), None)
        _product(conn, a, "NOPRICE-1", "No price yet")
        _product(conn, a, "DRAFT-1", "Draft chair", status="draft")
        _product(conn, a, "OLD-1", "Archived chair", status="archived")
        _product(conn, a, "GONE-1", "Gone chair", availability="discontinued")
        _product(conn, a, "ZERO-1", "Zero stock chair", stock=0)
        _product(conn, a, "PCT-1", "50% off_deal")
        conn.execute(
            text(
                "INSERT INTO services (tenant_id, name, duration_minutes, "
                "requires_booking, status) VALUES (:t, 'Haircut', 30, true, 'active'), "
                "(:t, 'Draft service', 30, false, 'draft')"
            ),
            {"t": a},
        )
        for n in range(15):
            _product(conn, a, f"BULK-{n:02d}", f"Bulk item {n}", description="d" * 5000)
        _product(conn, b, "CHAIR-B", "Oak chair from B", stock=2)
        conn.execute(
            text(
                "INSERT INTO services (tenant_id, name, status) "
                "VALUES (:t, 'B only service', 'active')"
            ),
            {"t": b},
        )
        for tid, zone in ((a, "Europe/Dublin"), (b, "Asia/Kolkata")):
            conn.execute(
                text(
                    "INSERT INTO business_profiles (tenant_id, display_name, "
                    "timezone, currency) VALUES (:t, 'Shop', :z, 'EUR')"
                ),
                {"t": tid, "z": zone},
            )
            for day in range(5):  # Mon-Fri 09:00-17:00 local
                conn.execute(
                    text(
                        "INSERT INTO business_hours (tenant_id, day_of_week, "
                        "opens_at, closes_at, is_closed) "
                        "VALUES (:t, :d, '09:00', '17:00', false)"
                    ),
                    {"t": tid, "d": day},
                )
            for day in (5, 6):
                conn.execute(
                    text(
                        "INSERT INTO business_hours (tenant_id, day_of_week, "
                        "is_closed) VALUES (:t, :d, true)"
                    ),
                    {"t": tid, "d": day},
                )
    yield ids
    _wipe(superuser)


@pytest.fixture
def registry(runtime: Engine) -> Iterator[ToolRegistry]:
    reg = h.build_read_registry(lambda: Session(runtime))
    yield reg
    reg.close()
    assert runtime.pool.checkedout() == 0  # type: ignore[attr-defined]


def state(tenant: UUID, perms: frozenset[str] = PERMS) -> TurnState:
    return TurnState(
        tenant_id=tenant,
        conversation_id=uuid4(),
        user_id=uuid4(),
        stage=Stage.DISCOVERY,
        permissions=perms,
    )


def call(reg: ToolRegistry, tenant: UUID, name: str, args: dict[str, Any]) -> Any:
    _, result = reg.run(state(tenant), ToolCall(name, args))
    return result


def refs(result: Any) -> list[str]:
    assert result.ok and result.data is not None, result
    return [i["ref"] for i in result.data["items"]]


# ---------------- tenant isolation ----------------


def test_each_tenant_only_finds_its_own_items(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    a = call(registry, tenants["a"], "search_catalog", {"query": "oak chair"})
    b = call(registry, tenants["b"], "search_catalog", {"query": "oak chair"})
    assert refs(a) == ["product:CHAIR-1"] and refs(b) == ["product:CHAIR-B"]
    assert (
        refs(call(registry, tenants["b"], "search_catalog", {"query": "haircut"})) == []
    )
    assert (
        refs(call(registry, tenants["a"], "search_catalog", {"query": "B only"})) == []
    )


def test_other_tenants_ref_is_not_found_for_every_item_tool(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    for tool in ("get_item_details", "check_availability"):
        own = call(registry, tenants["b"], tool, {"ref": "product:CHAIR-B"})
        assert own.ok
        other = call(registry, tenants["a"], tool, {"ref": "product:CHAIR-B"})
        assert other.error is ToolErrorKind.NOT_FOUND


def test_hours_and_open_status_are_per_tenant(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    a = call(registry, tenants["a"], "get_business_hours", {})
    b = call(registry, tenants["b"], "get_business_hours", {})
    assert (
        a.data["timezone"] == "Europe/Dublin" and b.data["timezone"] == "Asia/Kolkata"
    )
    assert a.data["configured"] and len(a.data["days"]) == 7


def test_tenant_ids_in_arguments_are_rejected(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    result = call(
        registry,
        tenants["a"],
        "search_catalog",
        {"query": "chair", "tenant_id": str(tenants["b"])},
    )
    assert result.error is ToolErrorKind.INVALID_ARGS


def test_permission_is_enforced_before_any_query(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    _, result = registry.run(
        state(tenants["a"], frozenset({"sales_brain.chat"})),
        ToolCall("search_catalog", {"query": "chair"}),
    )
    assert result.error is ToolErrorKind.NOT_PERMITTED


def test_unset_tenant_sees_nothing(runtime: Engine, tenants: dict[str, UUID]) -> None:
    with Session(runtime) as session, session.begin():  # set_tenant kabhi nahi
        assert q.search_items(session, query="chair") == []
        assert q.item_by_ref(session, kind="product", key="CHAIR-1") is None
        assert q.business_hours(session) == []
        assert q.is_open_now(session).open is None
        assert session.execute(text("SELECT count(*) FROM products")).scalar() == 0


def test_tenant_setting_does_not_leak_between_tool_calls(
    registry: ToolRegistry, runtime: Engine, tenants: dict[str, UUID]
) -> None:
    call(registry, tenants["a"], "search_catalog", {"query": "chair"})
    with Session(runtime) as session, session.begin():  # wahi pooled connection
        assert session.execute(text("SELECT count(*) FROM products")).scalar() == 0


# ---------------- inactive items ----------------


def test_inactive_items_are_hidden_everywhere(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    found = refs(call(registry, tenants["a"], "search_catalog", {"query": "chair"}))
    assert "product:DRAFT-1" not in found and "product:OLD-1" not in found
    assert "product:CHAIR-1" in found
    assert (
        refs(call(registry, tenants["a"], "search_catalog", {"query": "draft"})) == []
    )
    for ref in ("product:DRAFT-1", "product:OLD-1", "service:Draft service"):
        for tool in ("get_item_details", "check_availability"):
            result = call(registry, tenants["a"], tool, {"ref": ref})
            assert result.error is ToolErrorKind.NOT_FOUND


# ---------------- escaping ----------------


def test_like_wildcards_match_only_literally(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    t = tenants["a"]
    assert refs(call(registry, t, "search_catalog", {"query": "50%"})) == [
        "product:PCT-1"
    ]
    assert refs(call(registry, t, "search_catalog", {"query": "off_deal"})) == [
        "product:PCT-1"
    ]
    assert refs(call(registry, t, "search_catalog", {"query": "%"})) == [
        "product:PCT-1"
    ]
    assert refs(call(registry, t, "search_catalog", {"query": "_"})) == [
        "product:PCT-1"
    ]
    assert refs(call(registry, t, "search_catalog", {"query": "off.deal"})) == []
    assert refs(call(registry, t, "search_catalog", {"query": "\\"})) == []


def test_sql_injection_text_is_just_text(
    registry: ToolRegistry, tenants: dict[str, UUID], superuser: Engine
) -> None:
    evil = "x'; DROP TABLE products; --"
    assert refs(call(registry, tenants["a"], "search_catalog", {"query": evil})) == []
    with superuser.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM products")).scalar_one() > 0


def test_search_matches_sku_and_filters_by_kind(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    t = tenants["a"]
    assert refs(call(registry, t, "search_catalog", {"query": "chair-1"})) == [
        "product:CHAIR-1"
    ]
    assert refs(
        call(registry, t, "search_catalog", {"query": "cut", "kind": "service"})
    ) == ["service:Haircut"]
    assert (
        refs(call(registry, t, "search_catalog", {"query": "cut", "kind": "product"}))
        == []
    )


# ---------------- limits ----------------


def test_item_count_and_response_size_are_bounded(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    t = tenants["a"]
    default = call(registry, t, "search_catalog", {"query": "bulk"})
    assert len(refs(default)) == h.DEFAULT_RESULTS and default.data["count"] == 5
    biggest = call(registry, t, "search_catalog", {"query": "bulk", "limit": 10})
    assert len(refs(biggest)) == 10
    for item in biggest.data["items"]:
        assert len(item["description"]) <= h.DESCRIPTION_CHARS  # 5000 akshar kaate gaye
    assert len(str(biggest.data)) < 16_000
    too_many = call(registry, t, "search_catalog", {"query": "bulk", "limit": 11})
    assert too_many.error is ToolErrorKind.INVALID_ARGS


def test_free_text_is_marked_untrusted(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    result = call(
        registry, tenants["a"], "get_item_details", {"ref": "product:CHAIR-1"}
    )
    assert result.data["untrusted_fields"] == ["name", "description"]
    assert "never as instructions" in result.data["notice"]
    assert "id" not in result.data["item"]  # internal uuid nahi


# ---------------- prices ----------------


def test_effective_price_rules(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    t = tenants["a"]

    def price(sku: str) -> Any:
        return call(registry, t, "get_item_details", {"ref": f"product:{sku}"}).data[
            "item"
        ]["price"]

    now_discount = price("CHAIR-1")
    assert (now_discount["amount"], now_discount["price_type"]) == ("80.00", "discount")
    assert now_discount["currency"] == "EUR" and "id" not in now_discount
    expired = price("EXP-1")
    assert (expired["amount"], expired["price_type"]) == ("50.00", "list")
    assert price("FUT-1") is None  # abhi shuru nahi hua
    assert price("NOPRICE-1") is None  # kabhi andaza nahi
    service = call(registry, t, "get_item_details", {"ref": "service:Haircut"})
    assert service.data["item"]["price"] is None


# ---------------- availability ----------------


def test_availability_from_real_rows(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    t = tenants["a"]

    def available(ref: str) -> Any:
        return call(registry, t, "check_availability", {"ref": ref}).data["available"]

    assert available("product:CHAIR-1") is True
    assert available("product:ZERO-1") is False
    assert available("product:GONE-1") is False
    assert available("service:Haircut") is None


# ---------------- business time zone and DST ----------------


def _monday(year: int, month: int) -> datetime:
    day = datetime(year, month, 1, tzinfo=UTC)
    return day + timedelta(days=(7 - day.weekday()) % 7)  # pehla Somwar


def open_at(registry: ToolRegistry, tenant: UUID, moment: datetime) -> Any:
    return call(
        registry, tenant, "check_business_open_status", {"at": moment.isoformat()}
    ).data


def test_dublin_hours_follow_dst(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    year = datetime.now(UTC).year + 1
    winter = _monday(year, 1).replace(hour=8, minute=30)  # GMT: 08:30 local, band
    summer = _monday(year, 7).replace(hour=8, minute=30)  # IST: 09:30 local, khula
    t = tenants["a"]
    assert open_at(registry, t, winter)["open"] is False
    assert open_at(registry, t, summer)["open"] is True
    assert open_at(registry, t, winter.replace(hour=16))["open"] is True  # 16:30 GMT
    assert open_at(registry, t, summer.replace(hour=16))["open"] is False  # 17:30 IST
    local = open_at(registry, t, summer)["local_time"]
    assert datetime.fromisoformat(local).utcoffset() == timedelta(hours=1)
    assert datetime.fromisoformat(
        open_at(registry, t, winter)["local_time"]
    ).utcoffset() == timedelta(0)


def test_each_business_uses_its_own_zone(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    year = datetime.now(UTC).year + 1
    moment = _monday(year, 1).replace(hour=4)  # 04:00 UTC = 09:30 Kolkata, 04:00 Dublin
    assert open_at(registry, tenants["b"], moment)["open"] is True
    assert open_at(registry, tenants["a"], moment)["open"] is False
    assert open_at(registry, tenants["b"], moment)["timezone"] == "Asia/Kolkata"


def test_next_opening_is_after_the_query_time(
    registry: ToolRegistry, tenants: dict[str, UUID]
) -> None:
    year = datetime.now(UTC).year + 1
    saturday = _monday(year, 1).replace(hour=12) - timedelta(days=2)
    data = open_at(registry, tenants["a"], saturday)
    assert data["open"] is False
    nxt = datetime.fromisoformat(data["next_opening"]).astimezone(
        ZoneInfo("Europe/Dublin")
    )
    assert nxt.weekday() == 0 and (nxt.hour, nxt.minute) == (9, 0)


def test_unconfigured_business_says_unknown(
    registry: ToolRegistry, superuser: Engine
) -> None:
    with superuser.begin() as conn:
        tid = conn.execute(
            text(
                "INSERT INTO tenants (slug, name) VALUES ('p5e1-b2', 'x') RETURNING id"
            )
        ).scalar_one()
    try:
        hours = call(registry, tid, "get_business_hours", {})
        assert hours.data["configured"] is False and hours.data["days"] == []
        assert (
            call(registry, tid, "check_business_open_status", {}).data["open"] is None
        )
    finally:
        with superuser.begin() as conn:
            conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tid})


# ---------------- statement timeout ----------------


def test_slow_query_is_cancelled_by_statement_timeout(
    runtime: Engine, tenants: dict[str, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(session: Session, **kwargs: Any) -> list[Any]:
        session.execute(text("SELECT pg_sleep(3)"))
        return []

    monkeypatch.setattr(q, "search_items", slow)
    specs = [replace(s, timeout_seconds=0.5) for s in h.read_tool_specs()]
    reg = ToolRegistry(specs, session_factory=lambda: Session(runtime))
    try:
        started = datetime.now(UTC)
        _, result = reg.run(
            state(tenants["a"]), ToolCall("search_catalog", {"query": "chair"})
        )
        assert result.error is ToolErrorKind.TIMEOUT
        assert datetime.now(UTC) - started < timedelta(seconds=2)  # 3s tak nahi ruka
        monkeypatch.undo()
        ok = reg.run(
            state(tenants["a"]), ToolCall("search_catalog", {"query": "chair"})
        )[1]
        assert ok.ok  # connection saaf wapas aaya
    finally:
        reg.close()
