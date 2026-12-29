"""Products: banana, padhna, badalna aur archive karna (P3-1 PR C).

Delete kahin nahi hai: `status = archived` hi hatana hai, aur database me
app_runtime ke paas DELETE hai bhi nahi (0015).
"""

from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.api.business_common import (
    CatalogAccess,
    ReadAccess,
    SessionDep,
    changes_of,
    conflict,
    write_audit,
)
from app.business.validation import (
    Availability,
    Description,
    ItemStatus,
    Name,
    Sku,
    StockQuantity,
    UtcMoment,
)

router = APIRouter(prefix="/tenants/{tenant_id}/products", tags=["business"])

# Bandit yahan SQL jodne par tokta hai. FIELDS isi file ka constant hai aur
# har value sirf :named parameter se aati hai, kabhi string me judkar nahi.
FIELDS = (
    "id, sku, name, description, availability_status, stock_quantity, "
    "availability_updated_at, status"
)
INSERT_PRODUCT = (
    "INSERT INTO products (tenant_id, sku, name, description, "  # nosec B608
    "availability_status, "
    "stock_quantity, availability_updated_at, status) VALUES (:tenant_id, :sku, "
    ":name, :description, :availability_status, :stock_quantity, now(), :status) "
    f"RETURNING {FIELDS}"
)
SELECT_PRODUCT = f"SELECT {FIELDS} FROM products WHERE id = :id"  # nosec B608
LOCK_PRODUCT = SELECT_PRODUCT + " FOR UPDATE"
# Sku unique hai, isliye "is sku ke baad" se koi row na chhootti hai na dohrati.
LIST_PRODUCTS = (
    f"SELECT {FIELDS} FROM products "  # nosec B608
    "WHERE (CAST(:after AS text) IS NULL OR sku > :after) "
    "AND (CAST(:status AS text) IS NULL OR status = :status) "
    "ORDER BY sku LIMIT :limit"
)
# Jo field nahi bheja wo wahi rehta hai. availability_updated_at tabhi badalta hai
# jab stock ya availability badle, taaki "kitna purana data hai" sach rahe.
UPDATE_PRODUCT = (
    "UPDATE products SET sku = coalesce(:sku, sku), name = coalesce(:name, name), "
    "description = coalesce(:description, description), "
    "availability_status = coalesce(:availability_status, availability_status), "
    "stock_quantity = coalesce(:stock_quantity, stock_quantity), "
    "availability_updated_at = CASE WHEN :availability_changed THEN now() "
    "ELSE availability_updated_at END, status = coalesce(:status, status), "
    "updated_at = now() WHERE id = :id"
)
CONSTRAINTS = {
    "products_tenant_id_sku_key": (409, "sku already exists"),
    "products_stock_quantity_check": (422, "stock_quantity must not be negative"),
    "products_availability_check": (422, "availability_status is not allowed"),
    "products_status_check": (422, "status is not allowed"),
}
AVAILABILITY_FIELDS = ("availability_status", "stock_quantity")
NOT_FOUND = "Product not found"


class ProductOut(BaseModel):
    id: UUID
    sku: str
    name: str
    description: str | None
    availability_status: str
    stock_quantity: int | None
    availability_updated_at: UtcMoment | None
    status: str


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: Sku
    name: Name
    description: Description | None = None
    availability_status: Availability = "in_stock"
    stock_quantity: StockQuantity | None = None
    status: ItemStatus = "draft"


class ProductUpdate(BaseModel):
    """Jo field bheja wahi badlega. Hatane ke liye status archived bhejo."""

    model_config = ConfigDict(extra="forbid")

    sku: Sku | None = None
    name: Name | None = None
    description: Description | None = None
    availability_status: Availability | None = None
    stock_quantity: StockQuantity | None = None
    status: ItemStatus | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> Self:
        if all(value is None for value in self.model_dump().values()):
            raise ValueError("send at least one field")
        return self


class ProductPage(BaseModel):
    items: list[ProductOut]
    # Agle page ke liye `after` me yahi bhejo. None = aur kuch nahi.
    next_after: str | None


@router.post("", status_code=201)
def create_product(
    body: ProductCreate, access: CatalogAccess, session: SessionDep
) -> ProductOut:
    values = {**body.model_dump(), "tenant_id": access.tenant_id}
    try:
        row = session.execute(text(INSERT_PRODUCT), values).mappings().one()
    except IntegrityError as error:
        session.rollback()
        raise conflict(error, CONSTRAINTS) from None
    write_audit(
        session,
        access,
        action="product.create",
        resource_type="product",
        resource_id=row["id"],
        detail={"created": body.model_dump()},
    )
    session.commit()
    return ProductOut(**row)


@router.get("")
def list_products(
    access: ReadAccess,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after: Annotated[str | None, Query(max_length=64)] = None,
    status: ItemStatus | None = None,
) -> ProductPage:
    # Ek row zyada mangte hain: mili to matlab agla page hai.
    rows = (
        session.execute(
            text(LIST_PRODUCTS),
            {"after": after, "status": status, "limit": limit + 1},
        )
        .mappings()
        .all()
    )
    items = [ProductOut(**row) for row in rows[:limit]]
    return ProductPage(
        items=items, next_after=items[-1].sku if len(rows) > limit else None
    )


@router.get("/{product_id}")
def get_product(
    product_id: UUID, access: ReadAccess, session: SessionDep
) -> ProductOut:
    row = (
        session.execute(text(SELECT_PRODUCT), {"id": product_id})
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return ProductOut(**row)


@router.patch("/{product_id}")
def update_product(
    product_id: UUID,
    body: ProductUpdate,
    access: CatalogAccess,
    session: SessionDep,
) -> ProductOut:
    # FOR UPDATE: do requests ek saath aayein to audit me "pehle" wali value sahi rahe.
    before = (
        session.execute(text(LOCK_PRODUCT), {"id": product_id}).mappings().one_or_none()
    )
    if before is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    sent = body.model_dump()
    changes = changes_of(dict(before), sent)
    if not changes:
        return ProductOut(**before)
    availability_changed = any(name in changes for name in AVAILABILITY_FIELDS)
    try:
        session.execute(
            text(UPDATE_PRODUCT),
            {**sent, "id": product_id, "availability_changed": availability_changed},
        )
        after = (
            session.execute(text(SELECT_PRODUCT), {"id": product_id}).mappings().one()
        )
    except IntegrityError as error:
        session.rollback()
        raise conflict(error, CONSTRAINTS) from None
    write_audit(
        session,
        access,
        action="product.update",
        resource_type="product",
        resource_id=product_id,
        detail=changes,
    )
    session.commit()
    return ProductOut(**after)
