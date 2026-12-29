from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.admin_auth import require_platform_admin
from app.database.audit import record_audit_event
from app.database.dependencies import get_platform_session
from app.database.errors import violated_constraint
from app.database.tenant_context import set_tenant
from app.request_context import get_request_id

router = APIRouter(
    prefix="/tenants",
    tags=["tenants"],
    dependencies=[Depends(require_platform_admin)],
)

SessionDep = Annotated[Session, Depends(get_platform_session)]

INSERT_TENANT = (
    "INSERT INTO tenants (slug, name) VALUES (:slug, :name) "
    "RETURNING id, slug, name, status"
)
SELECT_TENANT = "SELECT id, slug, name, status FROM tenants WHERE slug = :slug"
LOCK_TENANT = SELECT_TENANT + " FOR UPDATE"
# Baaki sab values database ke default se aati hain.
INSERT_SETTINGS = "INSERT INTO tenant_settings (tenant_id) VALUES (:tenant_id)"
# Slug unique hai, isliye "is slug ke baad" se koi row na chhootti hai na dohrati.
LIST_TENANTS = (
    "SELECT id, slug, name, status FROM tenants "
    "WHERE (CAST(:after AS text) IS NULL OR slug > :after) "
    "AND (CAST(:status AS text) IS NULL OR status = :status) "
    "ORDER BY slug LIMIT :limit"
)
UPDATE_STATUS = "UPDATE tenants SET status = :status WHERE id = :id"


class TenantCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", min_length=2, max_length=50)
    name: str = Field(min_length=1, max_length=200)


class TenantOut(BaseModel):
    id: UUID
    slug: str
    name: str
    status: str


class TenantPage(BaseModel):
    items: list[TenantOut]
    # Agle page ke liye `after` me yahi bhejo. None = aur kuch nahi.
    next_after: str | None


class TenantStatusUpdate(BaseModel):
    # "deleted" yahan nahi: company hatana alag, soch samajh kar hone wala kaam hai.
    status: Literal["active", "suspended"]


@router.post("", status_code=201)
def create_tenant(body: TenantCreate, session: SessionDep) -> TenantOut:
    try:
        row = session.execute(
            text(INSERT_TENANT), {"slug": body.slug, "name": body.name}
        ).one()
    except IntegrityError as error:
        session.rollback()
        if violated_constraint(error) != "tenants_slug_key":
            raise
        raise HTTPException(status_code=409, detail="Slug already exists") from None
    # Settings aur audit naye tenant ke context me jaate hain (RLS ka WITH CHECK).
    set_tenant(session, row.id)
    session.execute(text(INSERT_SETTINGS), {"tenant_id": row.id})
    record_audit_event(
        session,
        tenant_id=row.id,
        actor_type="platform_admin",
        action="tenant.create",
        resource_type="tenant",
        resource_id=str(row.id),
        request_id=get_request_id(),
        detail={"slug": row.slug},
    )
    # Tenant, settings aur audit ek hi transaction me: teeno, ya ek bhi nahi.
    session.commit()
    return TenantOut(id=row.id, slug=row.slug, name=row.name, status=row.status)


@router.get("")
def list_tenants(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after: Annotated[str | None, Query(max_length=50)] = None,
    status: Literal["active", "suspended", "deleted"] | None = None,
) -> TenantPage:
    # Ek row zyada mangte hain: mili to matlab agla page hai.
    rows = session.execute(
        text(LIST_TENANTS), {"after": after, "status": status, "limit": limit + 1}
    ).all()
    items = [
        TenantOut(id=row.id, slug=row.slug, name=row.name, status=row.status)
        for row in rows[:limit]
    ]
    return TenantPage(
        items=items, next_after=items[-1].slug if len(rows) > limit else None
    )


@router.get("/{slug}")
def get_tenant(slug: str, session: SessionDep) -> TenantOut:
    row = session.execute(text(SELECT_TENANT), {"slug": slug}).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return TenantOut(id=row.id, slug=row.slug, name=row.name, status=row.status)


@router.patch("/{slug}")
def change_tenant_status(
    slug: str, body: TenantStatusUpdate, session: SessionDep
) -> TenantOut:
    """Suspend karte hi us company ke users ka access agli request se band."""
    # FOR UPDATE: do admin ek saath badlein to audit me "pehle" wali value sahi rahe.
    # Deleted tenant ko RLS yahan chhupa deti hai, isliye alag se dekhte hain.
    row = session.execute(text(LOCK_TENANT), {"slug": slug}).one_or_none()
    if row is None:
        if session.execute(text(SELECT_TENANT), {"slug": slug}).one_or_none():
            raise HTTPException(status_code=409, detail="Tenant is deleted")
        raise HTTPException(status_code=404, detail="Tenant not found")
    if row.status != body.status:
        session.execute(text(UPDATE_STATUS), {"id": row.id, "status": body.status})
        set_tenant(session, row.id)
        record_audit_event(
            session,
            tenant_id=row.id,
            actor_type="platform_admin",
            action="tenant.status_change",
            resource_type="tenant",
            resource_id=str(row.id),
            request_id=get_request_id(),
            detail={"from": row.status, "to": body.status},
        )
        session.commit()
    return TenantOut(id=row.id, slug=row.slug, name=row.name, status=body.status)
