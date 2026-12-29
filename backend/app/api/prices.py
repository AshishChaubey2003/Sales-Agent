"""Products aur services ke daam: history, naya daam, aur abhi ka daam (P3-1 PR D).

Daam kabhi jagah par nahi badalta: nayi row banti hai aur purani `valid_to` se
band hoti hai. PATCH sirf `valid_to` chhoo sakta hai (database me bhi app_runtime
ke paas sirf wahi UPDATE haq hai, 0015). Ek samay par ek item ke ek price_type ka
ek hi daam ho sakta hai: overlap database ka exclusion constraint rokta hai.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.business_common import (
    CatalogAccess,
    ReadAccess,
    SessionDep,
    changes_of,
    conflict,
    write_audit,
)
from app.auth.authorization import TenantAccess
from app.business.queries import effective_price, moment_of
from app.business.validation import Currency, Money, PriceType, UtcMoment

# Bandit yahan SQL jodne par tokta hai. FIELDS isi file ka constant hai aur
# har value sirf :named parameter se aati hai, kabhi string me judkar nahi.
FIELDS = "id, amount, currency, price_type, valid_from, valid_to"
CONSTRAINTS = {
    "product_prices_no_overlap": (
        409,
        "another price of this type already covers part of that period",
    ),
    "product_prices_validity_check": (422, "valid_to must be after valid_from"),
    "product_prices_amount_check": (422, "amount must not be negative"),
    "product_prices_currency_check": (422, "currency must be an ISO 4217 code"),
    "product_prices_type_check": (422, "price_type is not allowed"),
}
# Item hat nahi sakta (archive hota hai), par race me FK bhi mana kar sakta hai.
MISSING_ITEM = {
    "product_prices_product_fk": (404, "Product not found"),
    "product_prices_service_fk": (404, "Service not found"),
}
LIST_PRICES = (
    f"SELECT {FIELDS} FROM product_prices "  # nosec B608
    "WHERE coalesce(product_id, service_id) = :item_id "
    "ORDER BY valid_from DESC, id LIMIT :limit"
)
LOCK_PRICE = (
    f"SELECT {FIELDS} FROM product_prices WHERE id = :price_id "  # nosec B608
    "AND coalesce(product_id, service_id) = :item_id FOR UPDATE"
)
SELECT_PRICE = (
    f"SELECT {FIELDS} FROM product_prices WHERE id = :price_id "  # nosec B608
    "AND coalesce(product_id, service_id) = :item_id"
)
UPDATE_VALID_TO = (
    "UPDATE product_prices SET valid_to = :valid_to, updated_at = now() "
    "WHERE id = :price_id"
)


@dataclass(frozen=True)
class ItemKind:
    """Ek hi code dono tarah ke items par chalta hai; naam yahin ke constants hain."""

    name: str
    table: str
    column: str
    not_found: str

    @property
    def insert(self) -> str:
        return (
            "INSERT INTO product_prices (tenant_id, "  # nosec B608
            f"{self.column}, amount, currency, price_type, valid_from, valid_to) "
            "VALUES (:tenant_id, :item_id, :amount, :currency, :price_type, "
            f"coalesce(:valid_from, now()), :valid_to) RETURNING {FIELDS}"
        )

    @property
    def exists(self) -> str:
        return f"SELECT 1 FROM {self.table} WHERE id = :item_id"  # nosec B608


PRODUCT = ItemKind("product", "products", "product_id", "Product not found")
SERVICE = ItemKind("service", "services", "service_id", "Service not found")


class PriceOut(BaseModel):
    id: UUID
    amount: Decimal
    currency: str
    price_type: str
    valid_from: UtcMoment
    valid_to: UtcMoment | None


class PriceCreate(BaseModel):
    """`valid_from` na do to abhi se. `valid_to` None = agli soochna tak."""

    model_config = ConfigDict(extra="forbid")

    amount: Money
    currency: Currency
    price_type: PriceType = "list"
    valid_from: datetime | None = None
    valid_to: datetime | None = None


class PriceUpdate(BaseModel):
    """Sirf `valid_to`: daam aur currency kabhi nahi badalte, history bachti hai."""

    model_config = ConfigDict(extra="forbid")

    valid_to: datetime | None = None


class PriceList(BaseModel):
    items: list[PriceOut]


class EffectivePriceOut(BaseModel):
    """`price` None = us samay koi daam tay nahi (model kuch bana na le)."""

    at: UtcMoment
    price: PriceOut | None


def _prices(kind: ItemKind, item_id: UUID, session: Session, limit: int) -> PriceList:
    """Poori history, naye daam pehle."""
    _item_exists(session, kind, item_id)
    rows = (
        session.execute(text(LIST_PRICES), {"item_id": item_id, "limit": limit})
        .mappings()
        .all()
    )
    return PriceList(items=[PriceOut(**row) for row in rows])


def _create_price(
    kind: ItemKind,
    item_id: UUID,
    body: PriceCreate,
    access: TenantAccess,
    session: Session,
) -> PriceOut:
    _item_exists(session, kind, item_id)
    values = {**body.model_dump(), "tenant_id": access.tenant_id, "item_id": item_id}
    try:
        row = session.execute(text(kind.insert), values).mappings().one()
    except IntegrityError as error:
        session.rollback()
        raise conflict(error, {**CONSTRAINTS, **MISSING_ITEM}) from None
    write_audit(
        session,
        access,
        action="price.create",
        resource_type="price",
        resource_id=row["id"],
        detail={
            "created": {
                kind.name: str(item_id),
                "amount": str(row["amount"]),
                "currency": row["currency"],
                "price_type": row["price_type"],
                "valid_from": row["valid_from"].isoformat(),
                "valid_to": None
                if row["valid_to"] is None
                else row["valid_to"].isoformat(),
            }
        },
    )
    session.commit()
    return PriceOut(**row)


def _update_price(
    item_id: UUID,
    price_id: UUID,
    body: PriceUpdate,
    access: TenantAccess,
    session: Session,
) -> PriceOut:
    """Ek chalte daam ko khatam karna (ya uski khatam-tareekh badalna)."""
    # FOR UPDATE: do requests ek saath aayein to audit me "pehle" wali value sahi rahe.
    before = (
        session.execute(text(LOCK_PRICE), {"item_id": item_id, "price_id": price_id})
        .mappings()
        .one_or_none()
    )
    if before is None:
        raise HTTPException(status_code=404, detail="Price not found")
    changes = changes_of(dict(before), {"valid_to": body.valid_to}, partial=False)
    if not changes:
        return PriceOut(**before)
    try:
        session.execute(
            text(UPDATE_VALID_TO), {"price_id": price_id, "valid_to": body.valid_to}
        )
        after = (
            session.execute(
                text(SELECT_PRICE), {"item_id": item_id, "price_id": price_id}
            )
            .mappings()
            .one()
        )
    except IntegrityError as error:
        session.rollback()
        raise conflict(error, CONSTRAINTS) from None
    write_audit(
        session,
        access,
        action="price.update",
        resource_type="price",
        resource_id=price_id,
        detail=changes,
    )
    session.commit()
    return PriceOut(**after)


def _effective(
    kind: ItemKind, item_id: UUID, session: Session, at: datetime | None
) -> EffectivePriceOut:
    """Us samay chal raha daam: discount pehle, warna list, warna `price` None."""
    _item_exists(session, kind, item_id)
    moment = moment_of(at)
    price = effective_price(session, item_id, at=moment)
    return EffectivePriceOut(
        at=moment, price=None if price is None else PriceOut(**vars(price))
    )


def _item_exists(session: Session, kind: ItemKind, item_id: UUID) -> None:
    """RLS ki wajah se doosre tenant ka item bhi "nahi mila" hi hota hai."""
    if session.execute(text(kind.exists), {"item_id": item_id}).one_or_none() is None:
        raise HTTPException(status_code=404, detail=kind.not_found)


Limit = Annotated[int, Query(ge=1, le=200)]
At = Annotated[datetime | None, Query()]

# Do routers, ek hi kaam: upar wale functions. URL me har tarah ka apna naam.
product_prices_router = APIRouter(
    prefix="/tenants/{tenant_id}/products", tags=["business"]
)
service_prices_router = APIRouter(
    prefix="/tenants/{tenant_id}/services", tags=["business"]
)


@product_prices_router.get("/{product_id}/prices")
def list_product_prices(
    product_id: UUID, access: ReadAccess, session: SessionDep, limit: Limit = 100
) -> PriceList:
    return _prices(PRODUCT, product_id, session, limit)


@product_prices_router.post("/{product_id}/prices", status_code=201)
def create_product_price(
    product_id: UUID, body: PriceCreate, access: CatalogAccess, session: SessionDep
) -> PriceOut:
    return _create_price(PRODUCT, product_id, body, access, session)


@product_prices_router.patch("/{product_id}/prices/{price_id}")
def update_product_price(
    product_id: UUID,
    price_id: UUID,
    body: PriceUpdate,
    access: CatalogAccess,
    session: SessionDep,
) -> PriceOut:
    return _update_price(product_id, price_id, body, access, session)


@product_prices_router.get("/{product_id}/price")
def get_product_price(
    product_id: UUID, access: ReadAccess, session: SessionDep, at: At = None
) -> EffectivePriceOut:
    return _effective(PRODUCT, product_id, session, at)


@service_prices_router.get("/{service_id}/prices")
def list_service_prices(
    service_id: UUID, access: ReadAccess, session: SessionDep, limit: Limit = 100
) -> PriceList:
    return _prices(SERVICE, service_id, session, limit)


@service_prices_router.post("/{service_id}/prices", status_code=201)
def create_service_price(
    service_id: UUID, body: PriceCreate, access: CatalogAccess, session: SessionDep
) -> PriceOut:
    return _create_price(SERVICE, service_id, body, access, session)


@service_prices_router.patch("/{service_id}/prices/{price_id}")
def update_service_price(
    service_id: UUID,
    price_id: UUID,
    body: PriceUpdate,
    access: CatalogAccess,
    session: SessionDep,
) -> PriceOut:
    return _update_price(service_id, price_id, body, access, session)


@service_prices_router.get("/{service_id}/price")
def get_service_price(
    service_id: UUID, access: ReadAccess, session: SessionDep, at: At = None
) -> EffectivePriceOut:
    return _effective(SERVICE, service_id, session, at)
