import pytest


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
