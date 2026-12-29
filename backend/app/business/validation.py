"""Business data ke saanjhe Pydantic types. Ek hi jagah, taaki niyam na bikhre."""

from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import available_timezones

from pydantic import AfterValidator, Field

AVAILABILITY = ("in_stock", "limited", "out_of_stock", "discontinued")
ItemStatus = Literal["draft", "active", "archived"]
Availability = Literal["in_stock", "limited", "out_of_stock", "discontinued"]
PriceType = Literal["list", "discount"]


def _to_utc(moment: datetime) -> datetime:
    """Jawab hamesha UTC me: database session ka TimeZone jo bhi ho.

    Bina zone wala waqt UTC maana jata hai (design: sab kuch UTC me rakha jata hai).
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _known_timezone(name: str) -> str:
    # Database me bhi trigger yahi dekhta hai (0015); ye pehla, saaf 422 deta hai.
    if name not in available_timezones():
        raise ValueError("must be an IANA time zone, for example Europe/Dublin")
    return name


# ISO 4217: teen bade akshar. Database ka check bhi yahi hai.
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
TimeZoneName = Annotated[
    str, Field(min_length=1, max_length=64), AfterValidator(_known_timezone)
]
Name = Annotated[str, Field(min_length=1, max_length=200)]
Sku = Annotated[str, Field(min_length=1, max_length=64)]
Description = Annotated[str, Field(max_length=5000)]
ContactEmail = Annotated[
    str, Field(pattern=r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$", max_length=320)
]
# Sirf ginti ke aise akshar jo number me hote hain; naam ya text yahan nahi.
ContactPhone = Annotated[str, Field(pattern=r"^\+?[0-9][0-9 ()./-]{4,31}$")]
# Paisa hamesha Decimal: float kabhi nahi (DATABASE_DESIGN section 2).
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
UtcMoment = Annotated[datetime, AfterValidator(_to_utc)]
DayOfWeek = Annotated[int, Field(ge=0, le=6)]
DurationMinutes = Annotated[int, Field(ge=1, le=1440)]
StockQuantity = Annotated[int, Field(ge=0, le=1_000_000_000)]
ClockTime = time
