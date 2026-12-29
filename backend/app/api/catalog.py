"""Ek hi list me products aur services, unke abhi ke daam ke saath (P3-1 PR D).

Yahi read model aage ke agent tools bhi istemal karenge, isliye daam, stock aur
samay seedhe SQL se aate hain. `price` None ka matlab: daam tay nahi hai.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.api.business_common import ReadAccess, SessionDep
from app.api.prices import PriceOut
from app.business.queries import catalog, moment_of
from app.business.validation import ItemStatus, UtcMoment

router = APIRouter(prefix="/tenants/{tenant_id}/catalog", tags=["business"])


class CatalogItemOut(BaseModel):
    kind: str
    id: UUID
    name: str
    description: str | None
    availability_status: str | None
    stock_quantity: int | None
    duration_minutes: int | None
    requires_booking: bool | None
    price: PriceOut | None


class CatalogOut(BaseModel):
    at: UtcMoment
    items: list[CatalogItemOut]
    # Agle page ke liye `after` me yahi bhejo ("product:SKU-1" jaisa).
    next_after: str | None


@router.get("")
def get_catalog(
    access: ReadAccess,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after: Annotated[str | None, Query(max_length=256)] = None,
    status: ItemStatus | None = "active",
    at: Annotated[datetime | None, Query()] = None,
) -> CatalogOut:
    """Default sirf `active` items; `status` khaali karne ke liye `all` bhejo."""
    page = catalog(session, status=status, after=after, limit=limit, at=at)
    return CatalogOut(
        at=moment_of(at),
        items=[
            CatalogItemOut(
                kind=item.kind,
                id=item.id,
                name=item.name,
                description=item.description,
                availability_status=item.availability_status,
                stock_quantity=item.stock_quantity,
                duration_minutes=item.duration_minutes,
                requires_booking=item.requires_booking,
                price=None if item.price is None else PriceOut(**vars(item.price)),
            )
            for item in page.items
        ],
        next_after=page.next_after,
    )
