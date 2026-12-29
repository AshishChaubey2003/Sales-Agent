"""Tenant ka business profile: naam, time zone, currency aur contact (P3-1 PR B)."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.api.business_common import (
    ProfileAccess,
    ReadAccess,
    SessionDep,
    changes_of,
    conflict,
    write_audit,
)
from app.business.validation import (
    ContactEmail,
    ContactPhone,
    Currency,
    Description,
    Name,
    TimeZoneName,
)

router = APIRouter(prefix="/tenants/{tenant_id}/business-profile", tags=["business"])

# Bandit yahan SQL jodne par tokta hai. FIELDS isi file ka constant hai aur
# har value sirf :named parameter se aati hai, kabhi string me judkar nahi.
FIELDS = "display_name, description, timezone, currency, contact_email, contact_phone"
SELECT_PROFILE = f"SELECT {FIELDS} FROM business_profiles"  # nosec B608
LOCK_PROFILE = SELECT_PROFILE + " FOR UPDATE"
INSERT_PROFILE = (
    "INSERT INTO business_profiles "  # nosec B608
    f"(tenant_id, {FIELDS}) VALUES (:tenant_id, :display_name, :description, "
    ":timezone, :currency, :contact_email, :contact_phone)"
)
UPDATE_PROFILE = (
    "UPDATE business_profiles SET display_name = :display_name, "
    "description = :description, timezone = :timezone, currency = :currency, "
    "contact_email = :contact_email, contact_phone = :contact_phone, "
    "updated_at = now() WHERE tenant_id = :tenant_id"
)
# Pydantic pehle hi rok deta hai; ye database ka apna jaal hai.
CONSTRAINTS = {
    "business_profiles_timezone_check": (422, "timezone must be an IANA time zone"),
    "business_profiles_currency_check": (422, "currency must be an ISO 4217 code"),
    "business_profiles_display_name_check": (422, "display_name must not be empty"),
}
NOT_FOUND = "Business profile not set"


class BusinessProfileOut(BaseModel):
    display_name: str
    description: str | None
    timezone: str
    currency: str
    contact_email: str | None
    contact_phone: str | None


class BusinessProfileIn(BaseModel):
    """PUT poora profile likhta hai: na bheja hua optional field khaali ho jata hai."""

    model_config = ConfigDict(extra="forbid")

    display_name: Name
    timezone: TimeZoneName
    currency: Currency
    description: Description | None = None
    contact_email: ContactEmail | None = None
    contact_phone: ContactPhone | None = None


@router.get("")
def get_business_profile(access: ReadAccess, session: SessionDep) -> BusinessProfileOut:
    row = session.execute(text(SELECT_PROFILE)).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return BusinessProfileOut(**row)


@router.put("")
def put_business_profile(
    body: BusinessProfileIn, access: ProfileAccess, session: SessionDep
) -> BusinessProfileOut:
    """Profile banata hai ya poora badal deta hai (ek row per tenant)."""
    # FOR UPDATE: do admin ek saath likhein to audit me "pehle" wali value sahi rahe.
    before = session.execute(text(LOCK_PROFILE)).mappings().one_or_none()
    sent = body.model_dump()
    values = {**sent, "tenant_id": access.tenant_id}
    try:
        if before is None:
            session.execute(text(INSERT_PROFILE), values)
            detail = {"created": sent}
            action = "business_profile.create"
        else:
            changes = changes_of(dict(before), sent, partial=False)
            if not changes:
                return BusinessProfileOut(**before)
            session.execute(text(UPDATE_PROFILE), values)
            detail, action = changes, "business_profile.update"
    except IntegrityError as error:
        session.rollback()
        raise conflict(error, CONSTRAINTS) from None
    write_audit(
        session,
        access,
        action=action,
        resource_type="business_profile",
        resource_id=access.tenant_id,
        detail=detail,
    )
    session.commit()
    return BusinessProfileOut(**sent)
