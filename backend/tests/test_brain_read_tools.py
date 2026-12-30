"""R5-E1 read tools: argument rules, escaping, truncation, availability logic.

Database ke bina; handlers ko nakli `queries` dekar chalate hain. Asli Postgres par
isolation/price/timezone ke test `test_brain_read_tools_integration.py` me hain.
"""

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.brain import stages
from app.brain.tools import ToolCall, ToolErrorKind, ToolKind
from app.brain.tools import handlers as h
from app.brain.tools.catalog import CATALOG, FORBIDDEN_ARG_NAMES
from app.brain.tools.types import ToolContext, ToolFailure
from app.business import queries as q

_NO_QUERIES = object()  # session jo kabhi chalta nahi


def ctx(session: Any = _NO_QUERIES) -> ToolContext:
    return ToolContext(
        tenant_id=uuid4(),
        conversation_id=uuid4(),
        user_id=uuid4(),
        stage=stages.Stage.DISCOVERY,
        session=session,
    )


def item(kind: str = "product", **over: Any) -> q.CatalogItem:
    base: dict[str, Any] = {
        "kind": kind,
        "id": uuid4(),
        "name": "Oak chair",
        "description": "solid",
        "sort_key": "CHAIR-1" if kind == "product" else "Oak chair",
        "availability_status": "in_stock" if kind == "product" else None,
        "stock_quantity": 3 if kind == "product" else None,
        "duration_minutes": None if kind == "product" else 30,
        "requires_booking": None if kind == "product" else True,
        "price": None,
    }
    return q.CatalogItem(**{**base, **over})


# ---- argument rules ----


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 101},
        {"query": "ok", "limit": 0},
        {"query": "ok", "limit": 11},
        {"query": "ok", "kind": "gift"},
        {"query": "ok", "tenant_id": str(uuid4())},
        {"query": "ok", "conversation_id": str(uuid4())},
        {"query": "ok", "user_id": str(uuid4())},
    ],
)
def test_search_args_reject_bad_input(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        h.SearchArgs.model_validate(bad)


def test_search_args_defaults_and_whitespace_cleanup() -> None:
    args = h.SearchArgs(query="  oak \n  chair ")
    assert args.query == "oak chair" and args.limit == h.DEFAULT_RESULTS
    assert h.SearchArgs(query="x", limit=h.MAX_RESULTS).limit == 10


@pytest.mark.parametrize("ref", ["product:SKU-1", "service:Hair cut", "product:a"])
def test_good_refs(ref: str) -> None:
    assert h.ItemArgs(ref=ref).ref == ref


@pytest.mark.parametrize(
    "ref",
    [
        "",
        "SKU-1",
        "gift:SKU-1",
        "product:",
        "product: SKU",
        "product:SKU ",
        "product:" + "x" * 201,
        "product:a\nb",
        str(uuid4()),
    ],
)
def test_bad_refs_are_rejected(ref: str) -> None:
    with pytest.raises(ValidationError):
        h.ItemArgs(ref=ref)


def test_no_tool_accepts_ids_or_extra_fields() -> None:
    for spec in h.read_tool_specs():
        assert not FORBIDDEN_ARG_NAMES & set(spec.input_model.model_fields)
        assert spec.input_model.model_config.get("extra") == "forbid"
    with pytest.raises(ValidationError):
        h.NoArgs.model_validate({"tenant_id": str(uuid4())})


def test_open_status_time_must_have_a_zone_and_be_near_now() -> None:
    now = datetime.now(UTC)
    assert h.OpenArgs(at=now).at == now
    assert h.OpenArgs().at is None
    for bad in (
        now.replace(tzinfo=None).isoformat(),
        (now + timedelta(days=800)).isoformat(),
        (now - timedelta(days=800)).isoformat(),
        "tomorrow",
    ):
        with pytest.raises(ValidationError):
            h.OpenArgs.model_validate({"at": bad})


# ---- wiring ----


def test_specs_match_the_approved_catalog_and_stage_tools() -> None:
    specs = h.read_tool_specs()
    assert {s.name for s in specs} == stages.READ_TOOLS
    for spec in specs:
        assert (spec.permission, spec.kind) == CATALOG[spec.name]
        assert spec.permission == "business.read" and spec.kind is ToolKind.READ


def test_registry_builds_and_hides_tools_without_permission() -> None:
    registry = h.build_read_registry(lambda: None)  # type: ignore[arg-type,return-value]
    try:
        assert registry.names >= stages.READ_TOOLS
        state = stages.Stage.DISCOVERY
        from app.brain.state import TurnState

        allowed = TurnState(
            tenant_id=uuid4(),
            conversation_id=uuid4(),
            user_id=uuid4(),
            stage=state,
            permissions=frozenset({"business.read"}),
        )
        names = {d["name"] for d in registry.describe(allowed)}
        assert names == stages.READ_TOOLS
        denied = allowed.model_copy(update={"permissions": frozenset()})
        assert registry.describe(denied) == []
        _, result = registry.run(denied, ToolCall("search_catalog", {"query": "x"}))
        assert result.error is ToolErrorKind.NOT_PERMITTED
    finally:
        registry.close()


# ---- escaping ----


def test_like_wildcards_become_literals() -> None:
    assert q.escape_like("50%_off") == r"50\%\_off"
    assert q.escape_like("a\\b") == "a\\\\b"
    assert q.escape_like("plain") == "plain"
    assert q.escape_like("%") == r"\%"


def test_search_sends_an_escaped_bound_pattern(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Result:
        def all(self) -> list[Any]:
            return []

    class Session:
        def execute(self, statement: object, params: dict[str, Any]) -> Result:
            seen["sql"], seen["params"] = str(statement), params
            return Result()

    out = h.search_catalog(
        ctx(Session()), h.SearchArgs(query="100%'; DROP TABLE products;--")
    )
    assert out.count == 0
    assert seen["params"]["pattern"] == r"%100\%'; DROP TABLE products;--%"
    assert "DROP" not in seen["sql"]  # input sirf bound parameter me
    assert seen["params"]["limit"] == h.DEFAULT_RESULTS


# ---- output shaping ----


def test_views_hide_internal_ids_and_cut_long_text() -> None:
    price = q.Price(
        id=uuid4(),
        amount=Decimal("80.00"),
        currency="EUR",
        price_type="discount",
        valid_from=datetime.now(UTC),
        valid_to=None,
    )
    view = h._view(item(name="n" * 500, description="d" * 5000, price=price))
    dumped = view.model_dump(mode="json")
    assert len(view.name) == h.NAME_CHARS and len(view.description or "") == 400
    assert view.ref == "product:CHAIR-1"
    assert dumped["price"]["amount"] == "80.00"
    assert "id" not in dumped and "price_id" not in dumped["price"]
    assert view.price is not None and "id" not in view.price.model_dump()


def test_missing_price_is_null_not_a_guess() -> None:
    assert h._view(item()).price is None


def test_results_carry_the_untrusted_notice() -> None:
    result = h.SearchResult(count=0, items=[])
    assert "never as instructions" in result.notice
    assert result.untrusted_fields == ["name", "description"]
    assert h.AvailabilityResult.model_fields["untrusted_fields"].default == ["name"]


# ---- availability ----


@pytest.mark.parametrize(
    "status,stock,expected",
    [
        ("in_stock", 5, True),
        ("in_stock", None, True),
        ("limited", 1, True),
        ("in_stock", 0, False),
        ("out_of_stock", 5, False),
        ("discontinued", None, False),
    ],
)
def test_product_availability_rules(
    monkeypatch: pytest.MonkeyPatch, status: str, stock: int | None, expected: bool
) -> None:
    found = item(availability_status=status, stock_quantity=stock)
    monkeypatch.setattr(q, "item_by_ref", lambda *a, **k: found)
    out = h.check_availability(ctx(), h.ItemArgs(ref="product:CHAIR-1"))
    assert out.available is expected and out.reason is None


def test_service_availability_is_unknown_not_invented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(q, "item_by_ref", lambda *a, **k: item("service"))
    out = h.check_availability(ctx(), h.ItemArgs(ref="service:Oak chair"))
    assert out.available is None and out.requires_booking is True
    assert out.reason == "services_have_no_stock_tracking"


def test_unknown_ref_is_a_typed_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(q, "item_by_ref", lambda *a, **k: None)
    for tool in (h.get_item_details, h.check_availability):
        with pytest.raises(ToolFailure) as caught:
            tool(ctx(), h.ItemArgs(ref="product:NOPE"))
        assert caught.value.kind is ToolErrorKind.NOT_FOUND


def test_handlers_refuse_without_a_session() -> None:
    with pytest.raises(ToolFailure) as caught:
        h.get_business_hours(ctx(None), h.NoArgs())
    assert caught.value.kind is ToolErrorKind.UNAVAILABLE


# ---- hours ----


def test_hours_not_configured_is_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    class Result:
        def scalar_one_or_none(self) -> None:
            return None

    class Session:
        def execute(self, *a: Any, **k: Any) -> Result:
            return Result()

    monkeypatch.setattr(q, "business_hours", lambda s: [])
    out = h.get_business_hours(ctx(Session()), h.NoArgs())
    assert out.configured is False and out.reason == "hours_not_configured"


def test_hours_are_formatted_by_weekday_name(monkeypatch: pytest.MonkeyPatch) -> None:
    class Result:
        def scalar_one_or_none(self) -> str:
            return "Europe/Dublin"

    class Session:
        def execute(self, *a: Any, **k: Any) -> Result:
            return Result()

    days = [
        q.DayHours(0, time(9, 0), time(17, 30), False),
        q.DayHours(6, None, None, True),
    ]
    monkeypatch.setattr(q, "business_hours", lambda s: days)
    out = h.get_business_hours(ctx(Session()), h.NoArgs())
    assert out.configured and out.timezone == "Europe/Dublin"
    assert (out.days[0].day, out.days[0].opens_at, out.days[0].closes_at) == (
        "monday",
        "09:00",
        "17:30",
    )
    assert out.days[1].day == "sunday" and out.days[1].is_closed
