"""Manzoor tools ki fixed list: naam → (permission, kind).

Registry in se alag koi tool register nahi karta, aur kisi tool ki permission ya kind
badal nahi sakta. Naam `stages.py` ke tool sets se match hone chahiye (test me jaanch).
Consent/capture sirf `lead_capture` stage me chalte hain (stages.allowed_tools).
"""

from enum import StrEnum
from typing import Final

from app.brain import stages


class ToolKind(StrEnum):
    READ = "read"  # database padhta hai (tenant transaction me)
    EFFECT = "effect"  # sirf validate karke pending effect banata hai; DB nahi chhoota


# Permissions migration 0013/0016 me seeded hain.
CATALOG: Final[dict[str, tuple[str, ToolKind]]] = {
    "search_catalog": ("business.read", ToolKind.READ),
    "get_item_details": ("business.read", ToolKind.READ),
    "check_availability": ("business.read", ToolKind.READ),
    "get_business_hours": ("business.read", ToolKind.READ),
    "check_business_open_status": ("business.read", ToolKind.READ),
    "record_consent": ("leads.capture", ToolKind.EFFECT),
    "capture_lead": ("leads.capture", ToolKind.EFFECT),
    "request_human_handoff": ("sales_brain.chat", ToolKind.EFFECT),
}

# Argument models me ye naam kabhi nahi: tenant/conversation/user server se aate hain.
FORBIDDEN_ARG_NAMES: Final = frozenset(
    {"tenant_id", "conversation_id", "user_id", "created_by_user_id", "permissions"}
)

if set(CATALOG) != stages.READ_TOOLS | stages.CONSENT_TOOLS | {stages.HANDOFF_TOOL}:
    raise RuntimeError("tool catalog and stage tool sets must list the same tools")
