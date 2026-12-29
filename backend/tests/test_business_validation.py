"""P3-1: business data ki validation aur chhote helpers, bina database ke."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import BaseModel, ValidationError

from app.api.business_common import changes_of
from app.api.business_hours import BusinessHoursIn, DayHoursIn
from app.api.business_profile import BusinessProfileIn
from app.api.prices import PriceCreate
from app.api.products import ProductCreate, ProductUpdate
from app.api.services import ServiceCreate, ServiceUpdate
from app.business.queries import moment_of
from app.business.validation import Currency, Money, TimeZoneName, UtcMoment


class Sample(BaseModel):
    currency: Currency
    timezone: TimeZoneName
    amount: Money


def sample(**fields: object) -> Sample:
    return Sample(
        **{"currency": "EUR", "timezone": "Europe/Dublin", "amount": "1.00", **fields}
    )


# --- types ---


@pytest.mark.parametrize("value", ["eur", "EURO", "E1R", "", "  "])
def test_currency_must_be_three_capitals(value: str) -> None:
    with pytest.raises(ValidationError):
        sample(currency=value)


@pytest.mark.parametrize("value", ["Mars/Olympus", "UTC+1", "Europe/dublin"])
def test_timezone_must_be_a_known_iana_zone(value: str) -> None:
    with pytest.raises(ValidationError, match="IANA"):
        sample(timezone=value)


@pytest.mark.parametrize("value", ["", "x" * 65])
def test_timezone_length_is_checked_before_the_list(value: str) -> None:
    with pytest.raises(ValidationError):
        sample(timezone=value)


@pytest.mark.parametrize("value", ["UTC", "Europe/Dublin", "Asia/Kolkata"])
def test_known_time_zones_are_accepted(value: str) -> None:
    assert sample(timezone=value).timezone == value


@pytest.mark.parametrize("value", ["-1", "1.005", "12345678901.00", "1.001"])
def test_money_limits(value: str) -> None:
    with pytest.raises(ValidationError):
        sample(amount=value)


def test_money_stays_decimal_and_never_float() -> None:
    assert sample(amount="19.99").amount == Decimal("19.99")
    assert isinstance(sample(amount=19.99).amount, Decimal)  # pyright: ignore[reportArgumentType]


# --- profile ---


def test_profile_needs_name_timezone_and_currency() -> None:
    with pytest.raises(ValidationError) as info:
        BusinessProfileIn()  # pyright: ignore[reportCallIssue]
    missing = {error["loc"][0] for error in info.value.errors()}
    assert missing == {"display_name", "timezone", "currency"}


@pytest.mark.parametrize(
    "fields",
    [
        {"contact_email": "not-an-email"},
        {"contact_email": "a@b"},
        {"contact_phone": "call me"},
        {"contact_phone": "12"},
        {"display_name": ""},
        {"display_name": "x" * 201},
        {"description": "x" * 5001},
        {"unknown": "x"},
    ],
)
def test_profile_rejects_bad_fields(fields: dict[str, str]) -> None:
    body = {
        "display_name": "Shop",
        "timezone": "Europe/Dublin",
        "currency": "EUR",
        **fields,
    }
    with pytest.raises(ValidationError):
        BusinessProfileIn(**body)


def test_profile_accepts_a_full_contact() -> None:
    profile = BusinessProfileIn(
        display_name="Shop",
        timezone="Europe/Dublin",
        currency="EUR",
        contact_email="hello@example.com",
        contact_phone="+353 (1) 555-0100",
    )
    assert profile.contact_phone == "+353 (1) 555-0100"


# --- hours ---


def week(**overrides: dict[str, object]) -> dict[str, object]:
    days: list[dict[str, object]] = [
        {"day_of_week": n, "opens_at": "09:00", "closes_at": "17:00"} for n in range(7)
    ]
    for index, fields in overrides.items():
        days[int(index)] = {"day_of_week": int(index), **fields}
    return {"days": days}


def test_all_seven_days_are_required() -> None:
    body = week()
    body["days"] = body["days"][:6]  # pyright: ignore[reportIndexIssue]
    with pytest.raises(ValidationError, match="all seven days"):
        BusinessHoursIn(**body)  # pyright: ignore[reportArgumentType]


def test_a_repeated_day_is_rejected() -> None:
    body = week()
    body["days"][3]["day_of_week"] = 2  # pyright: ignore[reportIndexIssue]
    with pytest.raises(ValidationError, match="once each"):
        BusinessHoursIn(**body)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"is_closed": True, "opens_at": "09:00"}, "closed day"),
        ({"is_closed": False}, "needs opens_at and closes_at"),
        ({"opens_at": "17:00", "closes_at": "09:00"}, "after opens_at"),
        ({"opens_at": "09:00", "closes_at": "09:00"}, "after opens_at"),
    ],
)
def test_a_day_must_make_sense(fields: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        DayHoursIn(day_of_week=0, **fields)  # pyright: ignore[reportArgumentType]


def test_a_closed_day_is_allowed() -> None:
    day = DayHoursIn(day_of_week=6, is_closed=True)
    assert (day.opens_at, day.closes_at) == (None, None)


@pytest.mark.parametrize("value", [-1, 7, 100])
def test_day_of_week_range(value: int) -> None:
    with pytest.raises(ValidationError):
        DayHoursIn(day_of_week=value, is_closed=True)


# --- products aur services ---


@pytest.mark.parametrize(
    "fields",
    [
        {"sku": ""},
        {"sku": "x" * 65},
        {"name": ""},
        {"availability_status": "maybe"},
        {"stock_quantity": -1},
        {"status": "deleted"},
        {"extra": "x"},
    ],
)
def test_product_create_rejects_bad_fields(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ProductCreate(**{"sku": "S1", "name": "Thing", **fields})  # pyright: ignore[reportArgumentType]


def test_product_defaults() -> None:
    product = ProductCreate(sku="S1", name="Thing")
    assert (product.availability_status, product.status) == ("in_stock", "draft")


@pytest.mark.parametrize("model", [ProductUpdate, ServiceUpdate])
def test_an_empty_patch_is_refused(model: type[ProductUpdate | ServiceUpdate]) -> None:
    with pytest.raises(ValidationError, match="at least one field"):
        model()


@pytest.mark.parametrize(
    "fields", [{"name": ""}, {"duration_minutes": 0}, {"duration_minutes": 1441}]
)
def test_service_create_rejects_bad_fields(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ServiceCreate(**{"name": "Haircut", **fields})  # pyright: ignore[reportArgumentType]


def test_service_patch_can_switch_booking_off() -> None:
    assert ServiceUpdate(requires_booking=False).requires_booking is False


# --- prices ---


def test_price_defaults_to_a_list_price_from_now() -> None:
    price = PriceCreate(amount=Decimal("9.99"), currency="EUR")
    assert (price.price_type, price.valid_from, price.valid_to) == ("list", None, None)


@pytest.mark.parametrize(
    "fields",
    [{"price_type": "sale"}, {"amount": "-1"}, {"currency": "eur"}, {"extra": 1}],
)
def test_price_create_rejects_bad_fields(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        PriceCreate(**{"amount": "1.00", "currency": "EUR", **fields})  # pyright: ignore[reportArgumentType]


# --- helpers ---


def test_changes_of_reports_only_real_changes() -> None:
    before = {"name": "Old", "stock_quantity": 5, "status": "draft"}
    sent = {"name": "New", "stock_quantity": 5, "status": None}
    assert changes_of(before, sent) == {"name": {"from": "Old", "to": "New"}}


def test_changes_of_without_partial_treats_none_as_a_value() -> None:
    before = {"description": "Old"}
    assert changes_of(before, {"description": None}, partial=False) == {
        "description": {"from": "Old", "to": None}
    }


def test_changes_of_turns_values_into_json_friendly_text() -> None:
    before = {"amount": Decimal("1.50"), "valid_to": None}
    sent = {"amount": Decimal("2.00"), "valid_to": datetime(2027, 1, 1, tzinfo=UTC)}
    assert changes_of(before, sent, partial=False) == {
        "amount": {"from": "1.50", "to": "2.00"},
        "valid_to": {"from": None, "to": "2027-01-01 00:00:00+00:00"},
    }


class Moment(BaseModel):
    when: UtcMoment


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("2027-01-01T06:30:00+05:30", datetime(2027, 1, 1, 1, 0, tzinfo=UTC)),
        ("2027-01-01T01:00:00Z", datetime(2027, 1, 1, 1, 0, tzinfo=UTC)),
        ("2027-01-01T01:00:00", datetime(2027, 1, 1, 1, 0, tzinfo=UTC)),
    ],
)
def test_api_timestamps_are_always_utc(given: str, expected: datetime) -> None:
    assert Moment(when=given).when == expected  # pyright: ignore[reportArgumentType]
    assert Moment(when=given).when.tzinfo is UTC  # pyright: ignore[reportArgumentType]


def test_moment_of_assumes_utc_for_a_naive_time() -> None:
    assert moment_of(datetime(2027, 3, 1, 10)).tzinfo is UTC
    aware = datetime(2027, 3, 1, 10, tzinfo=UTC)
    assert moment_of(aware) == aware
    assert moment_of(None).tzinfo is UTC
