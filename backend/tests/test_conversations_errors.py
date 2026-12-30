"""R5-E3: error mapping table + no-store path rule. DB nahi chahiye."""

import pytest

from app.api.conversations import (
    MESSAGE_BY_CODE,
    STATUS_BY_CODE,
    brain_errors,
    http_error,
)
from app.api.middleware import NO_STORE_PATH
from app.brain import errors
from app.brain.errors import BrainError, BrainNotConfigured

EXPECTED = {
    errors.ConversationNotFound: 404,
    errors.ConversationForbidden: 403,
    errors.PermissionDenied: 403,
    errors.ConversationClosed: 409,
    errors.TurnInProgress: 409,
    errors.IdempotencyMismatch: 409,
    errors.Superseded: 409,
    errors.DuplicateUnresolved: 409,
    errors.InvalidTransition: 409,
    errors.InvalidInput: 422,
    BrainNotConfigured: 503,
}


@pytest.mark.parametrize(("cls", "status"), EXPECTED.items())
def test_every_brain_error_maps_to_the_specified_status(
    cls: type[BrainError], status: int
) -> None:
    error = cls("SELECT secret FROM leads -- Traceback ravi@example.com")
    http = http_error(error)
    assert http.status_code == status
    assert http.detail == {"code": cls.code, "message": MESSAGE_BY_CODE[cls.code]}
    assert "SELECT" not in str(http.detail) and "ravi" not in str(http.detail)
    assert set(STATUS_BY_CODE) == set(MESSAGE_BY_CODE)


def test_retry_after_only_on_turn_in_progress_with_floor_of_one() -> None:
    assert http_error(errors.TurnInProgress("x", retry_after=12)).headers == {
        "Retry-After": "12"
    }
    assert http_error(errors.TurnInProgress("x")).headers == {"Retry-After": "1"}
    assert http_error(errors.TurnInProgress("x", retry_after=0)).headers == {
        "Retry-After": "1"
    }
    assert http_error(errors.ConversationClosed("x")).headers is None


def test_unknown_code_is_a_safe_422() -> None:
    odd = BrainError("whatever")
    odd.code = "something_new"  # type: ignore[misc]
    http = http_error(odd)
    assert http.status_code == 422 and http.detail["code"] == "invalid_input"  # type: ignore[index]


def test_brain_errors_context_translates_only_brain_errors() -> None:
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught, brain_errors():
        raise errors.ConversationNotFound("x")
    assert caught.value.status_code == 404
    with pytest.raises(RuntimeError), brain_errors():
        raise RuntimeError("not ours")


@pytest.mark.parametrize(
    ("path", "matches"),
    [
        ("/tenants/abc/conversations", True),
        ("/tenants/abc/conversations/1/messages", True),
        ("/tenants/abc/conversations/1/close", True),
        ("/tenants/abc/settings", False),
        ("/health", False),
    ],
)
def test_no_store_applies_to_conversation_paths_only(path: str, matches: bool) -> None:
    assert bool(NO_STORE_PATH.fullmatch(path)) is matches


def test_resolve_actor_turns_a_vanished_membership_into_403_and_releases_tx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uuid import uuid4

    from fastapi import HTTPException

    from app.api import conversations as module
    from app.auth.actor import ActorUnavailable
    from app.auth.authorization import TenantAccess

    class Session:
        rolled_back = 0

        def rollback(self) -> None:
            self.rolled_back += 1

    def gone(_session: object, _access: object) -> None:
        raise ActorUnavailable("no permissions")

    monkeypatch.setattr(module, "load_actor", gone)
    session = Session()
    access = TenantAccess(tenant_id=uuid4(), user_id=uuid4())
    with pytest.raises(HTTPException) as caught:
        module.resolve_actor(session, access)  # type: ignore[arg-type]
    assert caught.value.status_code == 403 and caught.value.detail == "Access denied"
    assert session.rolled_back == 1
