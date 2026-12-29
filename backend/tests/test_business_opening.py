"""P3-1: khulne-band hone ka hisaab (time zone aur DST), bina database ke.

Session ki jagah ek nakli object hai jo wahi do sawaal jaanta hai jo is hisaab
ko chahiye: profile ka zone aur hafte ke din. SQL khud integration tests me
chalta hai.
"""

from datetime import UTC, datetime, time
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.orm import Session

from app.business.queries import OpeningState, is_open_now

WEEK = [(day, time(9), time(17), False) for day in range(5)] + [
    (5, None, None, True),
    (6, None, None, True),
]


class FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None


class FakeSession:
    """Sirf do sawaalon ka jawab deta hai, baaki par test hi fail ho jayega."""

    def __init__(self, zone: str | None, days: list[tuple[Any, ...]]) -> None:
        self.zone = zone
        self.days = days

    def execute(self, statement: object, params: object = None) -> FakeResult:
        sql = str(statement)
        if "timezone FROM business_profiles" in sql:
            return FakeResult([self.zone] if self.zone else [])
        assert "FROM business_hours" in sql, sql
        return FakeResult(
            [
                SimpleNamespace(
                    day_of_week=day, opens_at=opens, closes_at=closes, is_closed=closed
                )
                for day, opens, closes, closed in self.days
            ]
        )


def state(
    at: datetime,
    *,
    zone: str | None = "Europe/Dublin",
    days: list[tuple[Any, ...]] | None = None,
) -> OpeningState:
    session = FakeSession(zone, WEEK if days is None else days)
    return is_open_now(cast(Session, session), at=at)


# --- data na ho to "pata nahi" ---


def test_without_a_profile_the_answer_is_unknown() -> None:
    answer = state(datetime(2027, 3, 1, 10, tzinfo=UTC), zone=None)
    assert (answer.open, answer.reason) == (None, "profile_missing")
    assert answer.timezone is None and answer.next_opening is None


def test_without_hours_the_answer_is_unknown() -> None:
    answer = state(datetime(2027, 3, 1, 10, tzinfo=UTC), days=[])
    assert (answer.open, answer.reason) == (None, "hours_missing")
    assert answer.timezone == "Europe/Dublin"


# --- khula hai ya nahi ---


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2027, 3, 1, 8, 59, tzinfo=UTC), False),  # Monday, khulne se pehle
        (datetime(2027, 3, 1, 9, 0, tzinfo=UTC), True),  # theek khulte waqt
        (datetime(2027, 3, 1, 16, 59, tzinfo=UTC), True),
        (datetime(2027, 3, 1, 17, 0, tzinfo=UTC), False),  # band hote hi band
        (datetime(2027, 3, 6, 10, 0, tzinfo=UTC), False),  # Saturday band
    ],
)
def test_open_only_inside_the_days_window(moment: datetime, expected: bool) -> None:
    assert state(moment).open is expected


def test_the_local_weekday_decides_not_the_utc_one() -> None:
    """Kolkata me Monday subah 4:00 UTC Sunday hota hai, par wahan Monday hai."""
    monday_morning = datetime(2027, 3, 1, 4, 30, tzinfo=UTC)
    answer = state(monday_morning, zone="Asia/Kolkata")
    assert answer.open is True
    assert answer.local_time is not None and answer.local_time.hour == 10


def test_a_naive_time_is_read_as_utc() -> None:
    session = FakeSession("UTC", WEEK)
    answer = is_open_now(cast(Session, session), at=datetime(2027, 3, 1, 10))
    assert answer.open is True and answer.at.tzinfo is UTC


# --- DST ---


def test_dst_change_keeps_local_opening_hours() -> None:
    """Dublin me 28 March 2027 (Sunday) ko ghadi aage badhti hai.

    Dukan hamesha 09:00 local khulti hai, isliye wahi UTC samay pehle band aur
    baad me khula dikhta hai.
    """
    # Friday 26 March, winter: 08:30 UTC = 08:30 local, abhi band.
    assert state(datetime(2027, 3, 26, 8, 30, tzinfo=UTC)).open is False
    # Monday 29 March, summer: wahi 08:30 UTC = 09:30 local, khula.
    assert state(datetime(2027, 3, 29, 8, 30, tzinfo=UTC)).open is True


def test_next_opening_crosses_the_dst_change_correctly() -> None:
    """Friday 17:00 ke baad agla khulna Monday 09:00 local = 08:00 UTC (summer)."""
    friday_evening = datetime(2027, 3, 26, 18, 0, tzinfo=UTC)
    answer = state(friday_evening)
    assert answer.next_opening == datetime(2027, 3, 29, 8, 0, tzinfo=UTC)


def test_next_opening_is_today_when_the_day_has_not_started() -> None:
    answer = state(datetime(2027, 3, 1, 6, 0, tzinfo=UTC))
    assert answer.next_opening == datetime(2027, 3, 1, 9, 0, tzinfo=UTC)
    assert answer.open is False


def test_next_opening_skips_closed_days() -> None:
    answer = state(datetime(2027, 3, 5, 18, 0, tzinfo=UTC))  # Friday shaam
    assert answer.next_opening == datetime(2027, 3, 8, 9, 0, tzinfo=UTC)  # Monday


def test_next_opening_is_none_when_the_week_is_closed() -> None:
    closed = [(day, None, None, True) for day in range(7)]
    answer = state(datetime(2027, 3, 1, 10, tzinfo=UTC), days=closed)
    assert (answer.open, answer.next_opening) == (False, None)


def test_today_is_reported_with_its_hours() -> None:
    answer = state(datetime(2027, 3, 1, 10, tzinfo=UTC))
    assert answer.today is not None
    assert (answer.today.opens_at, answer.today.closes_at) == (time(9), time(17))
