"""Services: banana, padhna, badalna aur archive karna (P3-1 PR C).

Products jaisa hi, par SKU aur stock ki jagah samay aur booking. Delete yahan
bhi nahi hai: `status = archived` hi hatana hai.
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
    Description,
    DurationMinutes,
    ItemStatus,
    Name,
)

router = APIRouter(prefix="/tenants/{tenant_id}/services", tags=["business"])

# Bandit yahan SQL jodne par tokta hai. FIELDS isi file ka constant hai aur
# har value sirf :named parameter se aati hai, kabhi string me judkar nahi.
FIELDS = "id, name, description, duration_minutes, requires_booking, status"
INSERT_SERVICE = (
    "INSERT INTO services (tenant_id, name, description, "  # nosec B608
    "duration_minutes, "
    "requires_booking, status) VALUES (:tenant_id, :name, :description, "
    f":duration_minutes, :requires_booking, :status) RETURNING {FIELDS}"
)
SELECT_SERVICE = f"SELECT {FIELDS} FROM services WHERE id = :id"  # nosec B608
LOCK_SERVICE = SELECT_SERVICE + " FOR UPDATE"
# Naam unique hai, isliye "is naam ke baad" se koi row na chhootti hai na dohrati.
LIST_SERVICES = (
    f"SELECT {FIELDS} FROM services "  # nosec B608
    "WHERE (CAST(:after AS text) IS NULL OR name > :after) "
    "AND (CAST(:status AS text) IS NULL OR status = :status) "
    "ORDER BY name LIMIT :limit"
)
UPDATE_SERVICE = (
    "UPDATE services SET name = coalesce(:name, name), "
    "description = coalesce(:description, description), "
    "duration_minutes = coalesce(:duration_minutes, duration_minutes), "
    "requires_booking = coalesce(:requires_booking, requires_booking), "
    "status = coalesce(:status, status), updated_at = now() WHERE id = :id"
)
CONSTRAINTS = {
    "services_tenant_id_name_key": (409, "name already exists"),
    "services_duration_check": (422, "duration_minutes must be positive"),
    "services_status_check": (422, "status is not allowed"),
}
NOT_FOUND = "Service not found"


class ServiceOut(BaseModel):
    id: UUID
    name: str
    description: str | None
    duration_minutes: int | None
    requires_booking: bool
    status: str


class ServiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    description: Description | None = None
    duration_minutes: DurationMinutes | None = None
    requires_booking: bool = False
    status: ItemStatus = "draft"


class ServiceUpdate(BaseModel):
    """Jo field bheja wahi badlega. Hatane ke liye status archived bhejo."""

    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    description: Description | None = None
    duration_minutes: DurationMinutes | None = None
    requires_booking: bool | None = None
    status: ItemStatus | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> Self:
        if all(value is None for value in self.model_dump().values()):
            raise ValueError("send at least one field")
        return self


class ServicePage(BaseModel):
    items: list[ServiceOut]
    # Agle page ke liye `after` me yahi bhejo. None = aur kuch nahi.
    next_after: str | None


@router.post("", status_code=201)
def create_service(
    body: ServiceCreate, access: CatalogAccess, session: SessionDep
) -> ServiceOut:
    values = {**body.model_dump(), "tenant_id": access.tenant_id}
    try:
        row = session.execute(text(INSERT_SERVICE), values).mappings().one()
    except IntegrityError as error:
        session.rollback()
        raise conflict(error, CONSTRAINTS) from None
    write_audit(
        session,
        access,
        action="service.create",
        resource_type="service",
        resource_id=row["id"],
        detail={"created": body.model_dump()},
    )
    session.commit()
    return ServiceOut(**row)


@router.get("")
def list_services(
    access: ReadAccess,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after: Annotated[str | None, Query(max_length=200)] = None,
    status: ItemStatus | None = None,
) -> ServicePage:
    # Ek row zyada mangte hain: mili to matlab agla page hai.
    rows = (
        session.execute(
            text(LIST_SERVICES), {"after": after, "status": status, "limit": limit + 1}
        )
        .mappings()
        .all()
    )
    items = [ServiceOut(**row) for row in rows[:limit]]
    return ServicePage(
        items=items, next_after=items[-1].name if len(rows) > limit else None
    )


@router.get("/{service_id}")
def get_service(
    service_id: UUID, access: ReadAccess, session: SessionDep
) -> ServiceOut:
    row = (
        session.execute(text(SELECT_SERVICE), {"id": service_id})
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return ServiceOut(**row)


@router.patch("/{service_id}")
def update_service(
    service_id: UUID,
    body: ServiceUpdate,
    access: CatalogAccess,
    session: SessionDep,
) -> ServiceOut:
    # FOR UPDATE: do requests ek saath aayein to audit me "pehle" wali value sahi rahe.
    before = (
        session.execute(text(LOCK_SERVICE), {"id": service_id}).mappings().one_or_none()
    )
    if before is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    sent = body.model_dump()
    changes = changes_of(dict(before), sent)
    if not changes:
        return ServiceOut(**before)
    try:
        session.execute(text(UPDATE_SERVICE), {**sent, "id": service_id})
        after = (
            session.execute(text(SELECT_SERVICE), {"id": service_id}).mappings().one()
        )
    except IntegrityError as error:
        session.rollback()
        raise conflict(error, CONSTRAINTS) from None
    write_audit(
        session,
        access,
        action="service.update",
        resource_type="service",
        resource_id=service_id,
        detail=changes,
    )
    session.commit()
    return ServiceOut(**after)
