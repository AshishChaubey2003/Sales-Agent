"""Conversation ke status ke legal badlav aur kaun kya kar sakta hai.

`status` ka raasta: active → closed | handed_off. Wahan se aage koi badlav nahi.
`purged` sirf maintenance job lagata hai (DB trigger bhi yahi kehta hai), isliye yahan
kisi bhi user-path se `purged` legal nahi.
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from app.brain.errors import ConversationForbidden, InvalidTransition, PermissionDenied
from app.brain.stages import Status

PERM_CHAT: Final = "sales_brain.chat"
PERM_READ: Final = "conversations.read"
PERM_READ_ALL: Final = "conversations.read_all"

STATUS_TRANSITIONS: Final[dict[Status, frozenset[Status]]] = {
    Status.ACTIVE: frozenset({Status.CLOSED, Status.HANDED_OFF}),
    Status.CLOSED: frozenset(),
    Status.HANDED_OFF: frozenset(),
    Status.PURGED: frozenset(),
}


@dataclass(frozen=True)
class Actor:
    """Kaun kar raha hai. Dono cheezein authenticated request se aati hain."""

    user_id: UUID
    permissions: frozenset[str]


def can_transition(old: Status, new: Status) -> bool:
    return new in STATUS_TRANSITIONS[old]


def require_transition(old: Status, new: Status) -> None:
    if not can_transition(old, new):
        raise InvalidTransition(f"{old.value} -> {new.value} is not allowed")


def require_permission(actor: Actor, needed: str | Collection[str]) -> None:
    wanted = {needed} if isinstance(needed, str) else set(needed)
    if not wanted & actor.permissions:
        raise PermissionDenied("permission denied")


def require_owner_or_reader(actor: Actor, created_by: UUID | None) -> None:
    """Creator ya `conversations.read_all` wala hi aage badh sakta hai."""
    if created_by is not None and created_by == actor.user_id:
        return
    if PERM_READ_ALL in actor.permissions:
        return
    raise ConversationForbidden("not your conversation")
