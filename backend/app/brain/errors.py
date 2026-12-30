"""Conversation/turn ke typed errors. `code` API ke error code se milta hai (R5-F)."""


class BrainError(Exception):
    code = "brain_error"
    retry_after: int | None = None

    def __init__(self, message: str = "", *, retry_after: int | None = None) -> None:
        super().__init__(message or self.code)
        if retry_after is not None:
            self.retry_after = retry_after


class ConversationNotFound(BrainError):
    """Nahi hai, doosre tenant ki hai (RLS), ya purge ho chuki."""

    code = "not_found"


class ConversationForbidden(BrainError):
    """Isi tenant ki hai par ye user malik nahi aur `read_all` bhi nahi."""

    code = "forbidden"


class PermissionDenied(BrainError):
    code = "permission_denied"


class ConversationClosed(BrainError):
    code = "conversation_closed"


class TurnInProgress(BrainError):
    code = "turn_in_progress"


class IdempotencyMismatch(BrainError):
    code = "idempotency_mismatch"


class Superseded(BrainError):
    """Lease kho gayi (expire ya takeover): is worker ne kuch nahi likha."""

    code = "superseded"


class DuplicateUnresolved(BrainError):
    code = "duplicate_unresolved"


class InvalidTransition(BrainError):
    code = "invalid_transition"


class InvalidInput(BrainError):
    code = "invalid_input"


class BrainNotConfigured(BrainError):
    """Keys / LLM key / model set nahi: brain endpoints 503, baaki API chalti hai."""

    code = "brain_not_configured"
