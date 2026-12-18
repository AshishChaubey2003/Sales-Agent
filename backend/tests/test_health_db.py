from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.database.dependencies import get_session
from app.main import app


class WorkingSession:
    """Nakli session jisme query chal jati hai."""

    def execute(self, statement: object) -> None:
        return None


class BrokenSession:
    """Nakli session jisme database band hai."""

    def execute(self, statement: object) -> None:
        raise OperationalError("SELECT 1", {}, Exception("password=secret host=db"))


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield TestClient(app)
    app.dependency_overrides.clear()  # test ke baad override hata do


def use_session(session: object) -> None:
    app.dependency_overrides[get_session] = lambda: session


def test_health_db_returns_healthy(client: TestClient) -> None:
    use_session(WorkingSession())
    response = client.get("/health/db")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "database": "up"}


def test_health_db_returns_503_when_database_is_down(client: TestClient) -> None:
    use_session(BrokenSession())
    response = client.get("/health/db")
    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy", "database": "down"}


def test_error_details_are_not_in_response(client: TestClient) -> None:
    use_session(BrokenSession())
    response = client.get("/health/db")
    assert "secret" not in response.text
    assert "host=db" not in response.text
