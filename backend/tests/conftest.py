from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import Engine


class NoLimits:
    """Baaki tests ke liye: ginti nahi, taaki unhe Redis ki zaroorat na ho."""

    def hit(self, scope: str, identity: str, limit: int) -> None:
        return None

    blocked = hit


@pytest.fixture(autouse=True)
def no_rate_limits(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rate limit ke apne tests `real_limiter` marker se asli wala lete hain."""
    if request.node.get_closest_marker("real_limiter") is None:
        monkeypatch.setattr(
            "app.cache.rate_limit._build_limiter", lambda _redis: NoLimits()
        )


@contextmanager
def maintenance_role_parked(admin: Engine) -> Iterator[None]:
    """Nayi database par 0012 chalane se pehle app_maintenance ko kinare rakho.

    Roles poore server ke hote hain. Jis server par kisi database me 0014 lagi
    hai, wahan app_maintenance ke paas login aur grants hain, aur 0012 ka check
    (jo 0012 ke waqt sahi tha) nayi database par ruk jata hai. Test ke liye role
    ka naam badal do; baad me test wala role hatao aur purana wapas lao. SCRAM
    password naam badalne par bana rehta hai.
    """
    with admin.connect() as conn:
        conn.exec_driver_sql(
            "ALTER ROLE app_maintenance RENAME TO app_maintenance_parked"
        )
    try:
        yield
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql("DROP ROLE IF EXISTS app_maintenance")
            conn.exec_driver_sql(
                "ALTER ROLE app_maintenance_parked RENAME TO app_maintenance"
            )
