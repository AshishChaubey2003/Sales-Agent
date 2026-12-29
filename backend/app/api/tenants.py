from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.admin_auth import require_platform_admin
from app.database.audit import record_audit_event
from app.database.dependencies import get_session
from app.database.tenant_context import set_platform_admin, set_tenant
from app.request_context import get_request_id

router = APIRouter(
    prefix="/tenants",
    tags=["tenants"],
    dependencies=[Depends(require_platform_admin)],
)

SessionDep = Annotated[Session, Depends(get_session)]

INSERT_TENANT = (
    "INSERT INTO tenants (slug, name) VALUES (:slug, :name) "
    "RETURNING id, slug, name, status"
)
SELECT_TENANT = "SELECT id, slug, name, status FROM tenants WHERE slug = :slug"


class TenantCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", min_length=2, max_length=50)
    name: str = Field(min_length=1, max_length=200)


class TenantOut(BaseModel):
    id: UUID
    slug: str
    name: str
    status: str


@router.post("", status_code=201)
def create_tenant(body: TenantCreate, session: SessionDep) -> TenantOut:
    set_platform_admin(session)
    try:
        row = session.execute(
            text(INSERT_TENANT), {"slug": body.slug, "name": body.name}
        ).one()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Slug already exists") from None
    # Audit ka row naye tenant ke context me jata hai (RLS ka WITH CHECK).
    set_tenant(session, row.id)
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
    # Tenant aur audit ek hi transaction me. Audit fail to tenant bhi nahi banta.
    session.commit()
    return TenantOut(id=row.id, slug=row.slug, name=row.name, status=row.status)


@router.get("/{slug}")
def get_tenant(slug: str, session: SessionDep) -> TenantOut:
    set_platform_admin(session)
    row = session.execute(text(SELECT_TENANT), {"slug": slug}).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return TenantOut(id=row.id, slug=row.slug, name=row.name, status=row.status)
