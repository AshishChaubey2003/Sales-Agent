"""Hafte ke saat din ka khulne ka samay, aur "abhi khula hai?" (P3-1 PR B).

Din 0 = Monday se 6 = Sunday. PUT saato din ek saath likhta hai, ek transaction
me: ya poora hafta badalta hai, ya kuch bhi nahi.
"""

from datetime import datetime, time
from typing import Annotated, Any, Self

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import Row, text
from sqlalchemy.exc import IntegrityError

from app.api.business_common import (
    HoursAccess,
    ReadAccess,
    SessionDep,
    conflict,
    write_audit,
)
from app.business.queries import is_open_now
from app.business.validation import DayOfWeek, UtcMoment

router = APIRouter(prefix="/tenants/{tenant_id}/business-hours", tags=["business"])

SELECT_HOURS = (
    "SELECT day_of_week, opens_at, closes_at, is_closed FROM business_hours "
    "ORDER BY day_of_week"
)
LOCK_HOURS = (
    "SELECT day_of_week, opens_at, closes_at, is_closed FROM business_hours "
    "ORDER BY day_of_week FOR UPDATE"
)
# DELETE kisi ko nahi mila (0015), isliye har din upsert hota hai.
UPSERT_DAY = (
    "INSERT INTO business_hours (tenant_id, day_of_week, opens_at, closes_at, "
    "is_closed) VALUES (:tenant_id, :day_of_week, :opens_at, :closes_at, :is_closed) "
    "ON CONFLICT (tenant_id, day_of_week) DO UPDATE SET opens_at = excluded.opens_at, "
    "closes_at = excluded.closes_at, is_closed = excluded.is_closed, "
    "updated_at = now()"
)
CONSTRAINTS = {
    "business_hours_times_check": (
        422,
        "a closed day has no times; an open day needs opens_at before closes_at",
    ),
    "business_hours_day_check": (422, "day_of_week must be 0 (Monday) to 6 (Sunday)"),
}
NOT_SET = "Business hours not set"
NO_PROFILE = "Business profile not set"


class DayHoursIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day_of_week: DayOfWeek
    is_closed: bool = False
    opens_at: time | None = None
    closes_at: time | None = None

    @model_validator(mode="after")
    def _times_match_the_day(self) -> Self:
        if self.is_closed and (self.opens_at or self.closes_at):
            raise ValueError("a closed day must not have opens_at or closes_at")
        if not self.is_closed:
            if self.opens_at is None or self.closes_at is None:
                raise ValueError("an open day needs opens_at and closes_at")
            if self.closes_at <= self.opens_at:
                raise ValueError("closes_at must be after opens_at")
        return self


class DayHoursOut(BaseModel):
    day_of_week: int
    opens_at: time | None
    closes_at: time | None
    is_closed: bool


class BusinessHoursIn(BaseModel):
    """Saato din, ek baar me. Aadha hafta bhejne se bachne ke liye."""

    model_config = ConfigDict(extra="forbid")

    days: list[DayHoursIn]

    @model_validator(mode="after")
    def _every_weekday_once(self) -> Self:
        if sorted(day.day_of_week for day in self.days) != list(range(7)):
            raise ValueError("send all seven days, 0 (Monday) to 6 (Sunday), once each")
        return self


class BusinessHoursOut(BaseModel):
    days: list[DayHoursOut]


class OpeningStatusOut(BaseModel):
    """`at` ke waqt khula tha ya nahi, profile ke time zone ke hisaab se."""

    at: UtcMoment
    timezone: str
    # Profile ke apne zone me: yahi wo samay hai jo dukan ki ghadi dikhati hai.
    local_time: datetime
    open: bool
    today: DayHoursOut
    next_opening: UtcMoment | None


@router.get("")
def get_business_hours(access: ReadAccess, session: SessionDep) -> BusinessHoursOut:
    rows = session.execute(text(SELECT_HOURS)).mappings().all()
    if not rows:
        raise HTTPException(status_code=404, detail=NOT_SET)
    return BusinessHoursOut(days=[DayHoursOut(**row) for row in rows])


@router.put("")
def put_business_hours(
    body: BusinessHoursIn, access: HoursAccess, session: SessionDep
) -> BusinessHoursOut:
    before = {row.day_of_week: row for row in session.execute(text(LOCK_HOURS)).all()}
    days = sorted(body.days, key=lambda day: day.day_of_week)
    changes = {
        str(day.day_of_week): {
            "from": _as_text(before.get(day.day_of_week)),
            "to": _as_text(day),
        }
        for day in days
        if _as_text(before.get(day.day_of_week)) != _as_text(day)
    }
    if not changes:
        return BusinessHoursOut(days=[DayHoursOut(**day.model_dump()) for day in days])
    try:
        for day in days:
            session.execute(
                text(UPSERT_DAY), {**day.model_dump(), "tenant_id": access.tenant_id}
            )
    except IntegrityError as error:
        session.rollback()
        raise conflict(error, CONSTRAINTS) from None
    write_audit(
        session,
        access,
        action="business_hours.update",
        resource_type="business_hours",
        resource_id=access.tenant_id,
        detail=changes,
    )
    session.commit()
    return BusinessHoursOut(days=[DayHoursOut(**day.model_dump()) for day in days])


@router.get("/status")
def get_opening_status(
    access: ReadAccess,
    session: SessionDep,
    at: Annotated[datetime | None, Query()] = None,
) -> OpeningStatusOut:
    """Khula hai ya nahi, aaj ka samay, aur agli baar kab khulega.

    `at` na do to abhi ka waqt. Bina zone wala waqt UTC maana jata hai.
    """
    state = is_open_now(session, at=at)
    if state.reason == "profile_missing":
        raise HTTPException(status_code=404, detail=NO_PROFILE)
    if state.reason == "hours_missing" or state.today is None:
        raise HTTPException(status_code=404, detail=NOT_SET)
    return OpeningStatusOut(
        at=state.at,
        timezone=str(state.timezone),
        local_time=_required(state.local_time),
        open=bool(state.open),
        today=DayHoursOut(**vars(state.today)),
        next_opening=state.next_opening,
    )


def _as_text(day: "DayHoursIn | Row[Any] | None") -> str:
    """Do dinon ki tulna ke liye ek hi shakl, chahe row ho ya body ka din."""
    if day is None:
        return "not set"
    return "closed" if day.is_closed else f"{day.opens_at}-{day.closes_at}"


def _required(moment: datetime | None) -> datetime:
    if moment is None:  # pragma: no cover - today mila to local_time bhi hota hai
        raise HTTPException(status_code=404, detail=NOT_SET)
    return moment
