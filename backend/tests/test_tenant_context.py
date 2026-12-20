from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.database.tenant_context import set_tenant


class RecordingSession:
    """Nakli session jo yaad rakhta hai ki kaunsi query chali."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute(self, statement: Any, params: dict[str, Any]) -> None:
        self.calls.append((str(statement), params))


def test_set_tenant_uses_transaction_local_setting() -> None:
    session = RecordingSession()
    tenant_id = UUID("11111111-1111-1111-1111-111111111111")
    set_tenant(session, tenant_id)  # pyright: ignore[reportArgumentType]
    sql, params = session.calls[0]
    assert "set_config('app.tenant_id'" in sql
    assert "true" in sql
    assert params == {"tenant_id": str(tenant_id)}


def test_set_tenant_never_puts_the_id_inside_the_sql_text() -> None:
    session = RecordingSession()
    tenant_id = UUID("22222222-2222-2222-2222-222222222222")
    set_tenant(session, tenant_id)  # pyright: ignore[reportArgumentType]
    sql, _ = session.calls[0]
    assert str(tenant_id) not in sql


def test_session_type_is_accepted() -> None:
    assert Session is not None
