"""Business data padhne ke saanjhe sawaal (API aur aage ke agent tools ke liye).

Yahan sirf SELECT hain. Har sawaal usi session par chalta hai jisme tenant set ho
chuka hai (require_permission karta hai), isliye RLS khud doosre tenant ka data
rok deti hai; koi sawaal tenant_id khud se nahi jodta.

AI ke liye zaroori: daam, stock aur khulne ka samay sirf yahin se aate hain,
RAG se kabhi nahi. Data na mile to `reason` ke saath "pata nahi" lautta hai,
taaki model kuch bana na le. Naam aur description tenant ka likha hua data hai,
kabhi hidayat nahi.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Row, text
from sqlalchemy.orm import Session

# Ek samay par ek item ke ek price_type ka ek hi daam hota hai (exclusion
# constraint, 0015), isliye discount pehle, warna list.
EFFECTIVE_PRICE = (
    "SELECT id, amount, currency, price_type, valid_from, valid_to "
    "FROM product_prices WHERE coalesce(product_id, service_id) = :item_id "
    "AND valid_from <= :at AND (valid_to IS NULL OR valid_to > :at) "
    "ORDER BY (price_type = 'discount') DESC LIMIT 1"
)
SELECT_PROFILE_ZONE = "SELECT timezone FROM business_profiles"
SELECT_HOURS = (
    "SELECT day_of_week, opens_at, closes_at, is_closed FROM business_hours "
    "ORDER BY day_of_week"
)
# Dono tarah ke item ek saath, naam ke kram me, aur har ek ka abhi ka daam.
CATALOG = (
    "WITH items AS ("
    "SELECT 'product' AS kind, id, sku AS sort_key, name, description, "
    "availability_status, stock_quantity, NULL::integer AS duration_minutes, "
    "NULL::boolean AS requires_booking FROM products "
    "WHERE CAST(:status AS text) IS NULL OR status = :status "
    "UNION ALL "
    "SELECT 'service', id, name, name, description, NULL, NULL, duration_minutes, "
    "requires_booking FROM services "
    "WHERE CAST(:status AS text) IS NULL OR status = :status) "
    "SELECT i.*, p.price_id, p.amount, p.currency, p.price_type, p.valid_from, "
    "p.valid_to FROM items i "
    "LEFT JOIN LATERAL (SELECT id AS price_id, amount, currency, price_type, "
    "valid_from, valid_to "
    "FROM product_prices pp "
    "WHERE coalesce(pp.product_id, pp.service_id) = i.id "
    "AND pp.valid_from <= :at AND (pp.valid_to IS NULL OR pp.valid_to > :at) "
    "ORDER BY (pp.price_type = 'discount') DESC LIMIT 1) p ON true "
    "WHERE CAST(:after_kind AS text) IS NULL "
    "OR (i.kind, i.sort_key) > (:after_kind, :after_key) "
    "ORDER BY i.kind, i.sort_key LIMIT :limit"
)

# Agent tools ke liye: hamesha sirf `active` items (draft/archived kabhi nahi).
_ACTIVE_ITEMS = (
    "WITH items AS ("
    "SELECT 'product' AS kind, id, sku AS sort_key, name, description, "
    "availability_status, stock_quantity, NULL::integer AS duration_minutes, "
    "NULL::boolean AS requires_booking FROM products WHERE status = 'active' "
    "UNION ALL "
    "SELECT 'service', id, name, name, description, NULL, NULL, duration_minutes, "
    "requires_booking FROM services WHERE status = 'active') "
    "SELECT i.*, p.price_id, p.amount, p.currency, p.price_type, p.valid_from, "
    "p.valid_to FROM items i "
    "LEFT JOIN LATERAL (SELECT id AS price_id, amount, currency, price_type, "
    "valid_from, valid_to FROM product_prices pp "
    "WHERE coalesce(pp.product_id, pp.service_id) = i.id "
    "AND pp.valid_from <= :at AND (pp.valid_to IS NULL OR pp.valid_to > :at) "
    "ORDER BY (pp.price_type = 'discount') DESC LIMIT 1) p ON true "
)
SEARCH_ITEMS = (
    _ACTIVE_ITEMS + "WHERE (CAST(:kind AS text) IS NULL OR i.kind = :kind) "
    "AND (i.name ILIKE :pattern ESCAPE '\\' "
    "OR i.description ILIKE :pattern ESCAPE '\\' "
    "OR (i.kind = 'product' AND i.sort_key ILIKE :pattern ESCAPE '\\')) "
    "ORDER BY i.kind, i.sort_key LIMIT :limit"
)  # nosec B608
ITEM_BY_REF = _ACTIVE_ITEMS + "WHERE i.kind = :kind AND i.sort_key = :key LIMIT 1"  # nosec B608


@dataclass(frozen=True)
class Price:
    id: UUID
    amount: Decimal
    currency: str
    price_type: str
    valid_from: datetime
    valid_to: datetime | None


@dataclass(frozen=True)
class DayHours:
    day_of_week: int
    opens_at: time | None
    closes_at: time | None
    is_closed: bool


@dataclass(frozen=True)
class OpeningState:
    """`open` None ka matlab: pata nahi (profile ya hours set hi nahi hain)."""

    at: datetime
    open: bool | None
    timezone: str | None = None
    local_time: datetime | None = None
    today: DayHours | None = None
    next_opening: datetime | None = None
    reason: str | None = None


@dataclass(frozen=True)
class CatalogItem:
    kind: str
    id: UUID
    name: str
    description: str | None
    sort_key: str
    availability_status: str | None = None
    stock_quantity: int | None = None
    duration_minutes: int | None = None
    requires_booking: bool | None = None
    price: Price | None = None


@dataclass(frozen=True)
class CatalogPage:
    items: list[CatalogItem]
    next_after: str | None


def effective_price(
    session: Session, item_id: UUID, *, at: datetime | None = None
) -> Price | None:
    """Us samay chal raha daam: discount pehle, warna list, warna None."""
    row = session.execute(
        text(EFFECTIVE_PRICE), {"item_id": item_id, "at": moment_of(at)}
    ).one_or_none()
    return None if row is None else _price(row)


def business_hours(session: Session) -> list[DayHours]:
    rows = session.execute(text(SELECT_HOURS)).all()
    return [DayHours(r.day_of_week, r.opens_at, r.closes_at, r.is_closed) for r in rows]


def is_open_now(session: Session, *, at: datetime | None = None) -> OpeningState:
    """Abhi khula hai ya nahi, profile ke apne time zone me.

    Hafte ka din aur samay local zone me dekhte hain, isliye DST apne aap sahi
    hota hai. Raat bhar khula rehna (closes_at < opens_at) 0015 ka constraint
    hone hi nahi deta, isliye har din ek hi khidki hoti hai.
    """
    moment = moment_of(at)
    zone_name = session.execute(text(SELECT_PROFILE_ZONE)).scalar_one_or_none()
    if zone_name is None:
        return OpeningState(at=moment, open=None, reason="profile_missing")
    days = {day.day_of_week: day for day in business_hours(session)}
    if not days:
        return OpeningState(
            at=moment, open=None, timezone=zone_name, reason="hours_missing"
        )
    zone = ZoneInfo(zone_name)
    local = moment.astimezone(zone)
    today = days.get(local.weekday())
    now_open = bool(
        today is not None
        and not today.is_closed
        and today.opens_at is not None
        and today.closes_at is not None
        and today.opens_at <= local.time() < today.closes_at
    )
    return OpeningState(
        at=moment,
        open=now_open,
        timezone=zone_name,
        local_time=local,
        today=today,
        next_opening=_next_opening(zone, local, days),
    )


def catalog(
    session: Session,
    *,
    status: str | None = "active",
    after: str | None = None,
    limit: int = 50,
    at: datetime | None = None,
) -> CatalogPage:
    """Products aur services, har ek ke abhi ke daam ke saath.

    `after` pichle page ka `next_after` hai ("product:SKU-1" jaisa). Products
    pehle (sku ke kram me), phir services (naam ke kram me).
    """
    kind, key = after.split(":", 1) if after else (None, None)
    rows = session.execute(
        text(CATALOG),
        {
            "status": status,
            "after_kind": kind,
            "after_key": key,
            "limit": limit + 1,
            "at": moment_of(at),
        },
    ).all()
    items = [_catalog_item(row) for row in rows[:limit]]
    last = items[-1] if items else None
    return CatalogPage(
        items=items,
        next_after=(
            f"{last.kind}:{last.sort_key}"
            if last is not None and len(rows) > limit
            else None
        ),
    )


def _catalog_item(row: Row[Any]) -> CatalogItem:
    return CatalogItem(
        kind=row.kind,
        id=row.id,
        name=row.name,
        description=row.description,
        sort_key=row.sort_key,
        availability_status=row.availability_status,
        stock_quantity=row.stock_quantity,
        duration_minutes=row.duration_minutes,
        requires_booking=row.requires_booking,
        price=None if row.amount is None else _price(row, id_field="price_id"),
    )


def escape_like(text_: str) -> str:
    """ILIKE ke special akshar (\\, %, _) ko seedha akshar bana do (ESCAPE '\\')."""
    return text_.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_items(
    session: Session,
    *,
    query: str,
    kind: str | None = None,
    limit: int = 5,
    at: datetime | None = None,
) -> list[CatalogItem]:
    """Sirf `active` items, naam/sku/description me `query` (escape kiya hua) milne par.

    Kram pakka hai (kind, sort_key) aur `limit` ki hadd hamesha lagti hai.
    """
    rows = session.execute(
        text(SEARCH_ITEMS),
        {
            "pattern": f"%{escape_like(query)}%",
            "kind": kind,
            "limit": limit,
            "at": moment_of(at),
        },
    ).all()
    return [_catalog_item(row) for row in rows]


def item_by_ref(
    session: Session, *, kind: str, key: str, at: datetime | None = None
) -> CatalogItem | None:
    """Ek `active` item (product: sku, service: naam) uske abhi ke daam ke saath."""
    row = session.execute(
        text(ITEM_BY_REF), {"kind": kind, "key": key, "at": moment_of(at)}
    ).first()
    return None if row is None else _catalog_item(row)


def moment_of(at: datetime | None) -> datetime:
    """Hamesha ek pakka UTC waqt: bina zone wale waqt ko UTC maana jata hai."""
    if at is None:
        return datetime.now(UTC)
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _price(row: Row[Any], *, id_field: str = "id") -> Price:
    return Price(
        id=getattr(row, id_field),
        amount=row.amount,
        currency=row.currency,
        price_type=row.price_type,
        valid_from=row.valid_from,
        valid_to=row.valid_to,
    )


def _next_opening(
    zone: ZoneInfo, local: datetime, days: dict[int, DayHours]
) -> datetime | None:
    """Agli baar kab khulega (UTC me). Poora hafta band ho to None."""
    for ahead in range(8):
        day: date = (local + timedelta(days=ahead)).date()
        hours = days.get(day.weekday())
        if hours is None or hours.is_closed or hours.opens_at is None:
            continue
        opening = datetime.combine(day, hours.opens_at, tzinfo=zone)
        if opening > local:
            return opening.astimezone(UTC)
    return None
