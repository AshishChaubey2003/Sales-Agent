"""Conversation stages: ek explicit, deterministic transition table (S-1, in-house).

Sab kuch data hai aur pure functions me: na database, na LLM, na network. LLM sirf
`Intent` ka label suggest kar sakta hai; agla stage hamesha yahin ki table se aata
hai. Table me na milne wali jodi ka matlab hai "stage wahi rahe" (unknown pair →
stay), isliye koi bhi label kisi galat stage par nahi pahuncha sakta.

Design: p4-final-architecture-spec J (`brain/stages.py`), schema: migration 0016
(`conversations.stage`, `conversations.status`).
"""

from enum import StrEnum
from typing import Final

# S-12: ek turn me adhiktam itne tool calls aur itne rounds.
MAX_TOOL_CALLS_PER_TURN: Final = 4
MAX_TOOL_ROUNDS_PER_TURN: Final = 2
# Do aitraaz ke baad assistant human handoff ki peshkash karta hai (zabardasti nahi).
OBJECTION_HANDOFF_OFFER_AT: Final = 2


class Stage(StrEnum):
    """Wahi nau values jo `conversations_stage_check` (0016) me hain."""

    GREETING = "greeting"
    DISCOVERY = "discovery"
    QUALIFICATION = "qualification"
    RECOMMENDATION = "recommendation"
    OBJECTION_HANDLING = "objection_handling"
    LEAD_CAPTURE = "lead_capture"
    FOLLOW_UP = "follow_up"
    HUMAN_HANDOFF = "human_handoff"
    CLOSED = "closed"


class Status(StrEnum):
    """`conversations_status_check`. `purged` sirf maintenance job set karta hai."""

    ACTIVE = "active"
    CLOSED = "closed"
    HANDED_OFF = "handed_off"
    PURGED = "purged"


class Intent(StrEnum):
    """Customer ke message ka label. Salah-mashwara hai, consent ka faisla nahi."""

    GREET = "greet"
    ASK_CATALOG = "ask_catalog"  # product/service, daam, availability
    ASK_HOURS = "ask_hours"
    EXPRESS_INTEREST = "express_interest"
    SHARE_DETAILS = "share_details"  # customer apna contact dena chahta hai
    GIVE_CONSENT = "give_consent"
    DECLINE_CONSENT = "decline_consent"
    OBJECT = "object"
    ASK_HUMAN = "ask_human"
    FAREWELL = "farewell"
    OTHER = "other"


# In stages me baat-cheet khatam: koi transition bahar nahi jaata.
TERMINAL_STAGES: Final = frozenset({Stage.HUMAN_HANDOFF, Stage.CLOSED})
ACTIVE_STAGES: Final = frozenset(Stage) - TERMINAL_STAGES

# Stage → conversations.status. Baaki sab stage "active" hain.
STATUS_FOR_STAGE: Final = {
    Stage.HUMAN_HANDOFF: Status.HANDED_OFF,
    Stage.CLOSED: Status.CLOSED,
}

S = Stage
I = Intent  # noqa: E741  (table ko chhota rakhne ke liye)

# (stage, intent) → agla stage. Yahan sirf wo jodiyan hain jo stage BADALTI hain.
# Baaki har jodi (terminal stage samet) usi stage par rehti hai.
TRANSITIONS: Final[dict[tuple[Stage, Intent], Stage]] = {
    # greeting
    (S.GREETING, I.ASK_CATALOG): S.DISCOVERY,
    (S.GREETING, I.ASK_HOURS): S.DISCOVERY,
    (S.GREETING, I.EXPRESS_INTEREST): S.DISCOVERY,
    (S.GREETING, I.SHARE_DETAILS): S.DISCOVERY,
    (S.GREETING, I.OBJECT): S.OBJECTION_HANDLING,
    (S.GREETING, I.ASK_HUMAN): S.HUMAN_HANDOFF,
    (S.GREETING, I.FAREWELL): S.CLOSED,
    # discovery
    (S.DISCOVERY, I.EXPRESS_INTEREST): S.QUALIFICATION,
    (S.DISCOVERY, I.SHARE_DETAILS): S.QUALIFICATION,
    (S.DISCOVERY, I.OBJECT): S.OBJECTION_HANDLING,
    (S.DISCOVERY, I.ASK_HUMAN): S.HUMAN_HANDOFF,
    (S.DISCOVERY, I.FAREWELL): S.CLOSED,
    # qualification
    (S.QUALIFICATION, I.ASK_CATALOG): S.RECOMMENDATION,
    (S.QUALIFICATION, I.EXPRESS_INTEREST): S.RECOMMENDATION,
    (S.QUALIFICATION, I.SHARE_DETAILS): S.LEAD_CAPTURE,
    (S.QUALIFICATION, I.OBJECT): S.OBJECTION_HANDLING,
    (S.QUALIFICATION, I.ASK_HUMAN): S.HUMAN_HANDOFF,
    (S.QUALIFICATION, I.FAREWELL): S.CLOSED,
    # recommendation
    (S.RECOMMENDATION, I.EXPRESS_INTEREST): S.LEAD_CAPTURE,
    (S.RECOMMENDATION, I.SHARE_DETAILS): S.LEAD_CAPTURE,
    (S.RECOMMENDATION, I.OBJECT): S.OBJECTION_HANDLING,
    (S.RECOMMENDATION, I.ASK_HUMAN): S.HUMAN_HANDOFF,
    (S.RECOMMENDATION, I.FAREWELL): S.CLOSED,
    # objection_handling
    (S.OBJECTION_HANDLING, I.ASK_CATALOG): S.RECOMMENDATION,
    (S.OBJECTION_HANDLING, I.EXPRESS_INTEREST): S.RECOMMENDATION,
    (S.OBJECTION_HANDLING, I.SHARE_DETAILS): S.LEAD_CAPTURE,
    (S.OBJECTION_HANDLING, I.ASK_HUMAN): S.HUMAN_HANDOFF,
    (S.OBJECTION_HANDLING, I.FAREWELL): S.CLOSED,
    # lead_capture: consent ka jawab sirf yahin maana jaata hai
    (S.LEAD_CAPTURE, I.GIVE_CONSENT): S.FOLLOW_UP,
    (S.LEAD_CAPTURE, I.DECLINE_CONSENT): S.FOLLOW_UP,
    (S.LEAD_CAPTURE, I.OBJECT): S.OBJECTION_HANDLING,
    (S.LEAD_CAPTURE, I.ASK_HUMAN): S.HUMAN_HANDOFF,
    (S.LEAD_CAPTURE, I.FAREWELL): S.CLOSED,
    # follow_up: contact dobara dene par ek nayi consent peshkash
    (S.FOLLOW_UP, I.ASK_CATALOG): S.RECOMMENDATION,
    (S.FOLLOW_UP, I.SHARE_DETAILS): S.LEAD_CAPTURE,
    (S.FOLLOW_UP, I.OBJECT): S.OBJECTION_HANDLING,
    (S.FOLLOW_UP, I.ASK_HUMAN): S.HUMAN_HANDOFF,
    (S.FOLLOW_UP, I.FAREWELL): S.CLOSED,
}


def _legal_edges() -> frozenset[tuple[Stage, Stage]]:
    edges = {(stage, stage) for stage in Stage}
    edges.update((old, new) for (old, _intent), new in TRANSITIONS.items())
    # System ke raste (tool/policy/LLM-unavailable): active stage se handoff/close.
    for stage in ACTIVE_STAGES:
        edges.add((stage, Stage.HUMAN_HANDOFF))
        edges.add((stage, Stage.CLOSED))
    return frozenset(edges)


# Wo saare (purana, naya) jod jo likhe ja sakte hain; repository inhi ko maanta hai.
LEGAL_EDGES: Final = _legal_edges()

READ_TOOLS: Final = frozenset(
    {
        "search_catalog",
        "get_item_details",
        "check_availability",
        "get_business_hours",
        "check_business_open_status",
    }
)
CONSENT_TOOLS: Final = frozenset({"record_consent", "capture_lead"})
HANDOFF_TOOL: Final = "request_human_handoff"


def advance(stage: Stage, intent: Intent) -> Stage:
    """Agla stage. Terminal stage kabhi nahi hilta; table me na ho to stage wahi."""
    if stage in TERMINAL_STAGES:
        return stage
    return TRANSITIONS.get((stage, intent), stage)


def is_legal(old: Stage, new: Stage) -> bool:
    return (old, new) in LEGAL_EDGES


def status_for(stage: Stage) -> Status:
    return STATUS_FOR_STAGE.get(stage, Status.ACTIVE)


def allowed_tools(stage: Stage) -> frozenset[str]:
    """Is stage me LLM kaun se tools maang sakta hai (permission alag se check)."""
    if stage in TERMINAL_STAGES:
        return frozenset()
    tools = set(READ_TOOLS) | {HANDOFF_TOOL}
    if stage is Stage.LEAD_CAPTURE:
        tools |= CONSENT_TOOLS  # consent aur capture sirf lead_capture stage me
    return frozenset(tools)


def max_rounds(stage: Stage) -> int:
    return 0 if stage in TERMINAL_STAGES else MAX_TOOL_ROUNDS_PER_TURN


def should_offer_handoff(objection_count: int) -> bool:
    return objection_count >= OBJECTION_HANDOFF_OFFER_AT
