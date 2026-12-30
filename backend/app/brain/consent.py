"""Consent: fixed wording + deterministic matcher (design B5). Pure: na LLM, na DB.

Consent ka faisla sirf yahan ka code karta hai. LLM ka intent label salah hai; wo
kabhi grant nahi banata. Customer ka jawab tabhi dekha jaata hai jab wo prompt ke
turant baad ka message ho (`message_seq == prompt_seq + 1`). Order:

  1. 200 akshar / 8 tokens se bada, ya khaali       → AMBIGUOUS
  2. inkaar ka lafz (no, nahi, mat, stop ...)        → NEGATIVE   (veto, grant se pehle)
  3. "?" ya hedge (maybe, later, shayad, lekin ...)  → AMBIGUOUS  (veto, grant se pehle)
  4. poora jawab ek pakka affirmative phrase         → GRANT
  5. baaki sab                                       → AMBIGUOUS

Pehli AMBIGUOUS par ek baar dobara poochte hain; doosri par NEGATIVE maante hain.
"""

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final

CONSENT_VERSION: Final = "lead_capture.v1"
CONSENT_TEXTS: Final = MappingProxyType(
    {
        CONSENT_VERSION: (
            "May I save your name and your email or phone number so a member of the "
            "team can follow up with you about your enquiry? Your details are used "
            "only for that, and you can ask us to delete them. "
            "Please reply yes or no."
        )
    }
)
CONSENT_TEXT: Final = CONSENT_TEXTS[CONSENT_VERSION]
CONSENT_HASHES: Final = MappingProxyType(
    {
        version: hashlib.sha256(wording.encode("utf-8")).hexdigest()
        for version, wording in CONSENT_TEXTS.items()
    }
)
CONSENT_HASH: Final = CONSENT_HASHES[CONSENT_VERSION]

# Fixed jawab: inme kabhi customer ki value (email/phone/naam) nahi aati.
CLARIFY_REPLY: Final = "Sorry, I did not catch that. " + CONSENT_TEXT
GRANT_REPLY: Final = (
    "Thank you, your consent is recorded. Please share your name and your email "
    "or phone number."
)
DECLINE_REPLY: Final = (
    "No problem, I will not take your details. I am happy to keep answering your "
    "questions."
)
CAPTURED_REPLY: Final = (
    "Thank you, your details are saved and a member of the team will be in touch."
)
ALREADY_CAPTURED_REPLY: Final = (
    "Your details are already with us and the team will be in touch."
)
NO_CAPTURE_REPLY: Final = (
    "I cannot take contact details in this chat, but I can pass your request to a "
    "colleague who can follow up."
)
NO_CONSENT_REPLY: Final = (
    "I can only save your details after you agree. Please say yes if you would like "
    "the team to follow up."
)

MAX_CHARS: Final = 200
MAX_TOKENS: Final = 8

_NEGATIVE_TOKENS: Final = frozenset(
    {
        "no", "nope", "nah", "not", "never", "dont", "don't", "cant", "can't",
        "nahi", "nahin", "nai", "mat", "stop", "cancel", "withdraw", "revoke",
        "delete", "remove", "unsubscribe", "decline", "refuse",
    }
)  # fmt: skip
_HEDGE_TOKENS: Final = frozenset(
    {
        "maybe", "perhaps", "later", "wait", "hold", "but", "however", "if",
        "shayad", "baad", "lekin", "agar", "magar", "pehle", "abhi", "sochta",
        "sochti", "think", "depends",
    }
)  # fmt: skip
_AFFIRMATIVE: Final = frozenset(
    {
        "yes", "yeah", "yep", "yup", "ok", "okay", "sure", "agreed", "of course",
        "yes please", "yes sure", "ok sure", "okay sure", "sure thing", "go ahead",
        "i agree", "i consent", "yes i agree", "yes i consent",
        "haan", "han", "haan ji", "ha ji", "ji haan", "theek hai", "thik hai",
        "bilkul", "zaroor", "kar do", "haan bilkul", "haan zaroor", "haan kar do",
        "haan theek hai", "ji bilkul", "ji zaroor", "ok theek hai",
    }
)  # fmt: skip
_KEEP = re.compile(r"[^\w\s']", re.UNICODE)
_SPACES = re.compile(r"\s+")


class Verdict(StrEnum):
    AFFIRMATIVE = "affirmative"
    NEGATIVE = "negative"
    AMBIGUOUS = "ambiguous"


class Decision(StrEnum):
    GRANT = "grant"
    NEGATIVE = "negative"
    CLARIFY = "clarify"  # pehli ambiguity: ek baar dobara poocho
    STALE = "stale"  # message prompt ke turant baad ka nahi: koi faisla nahi


@dataclass(frozen=True)
class Resolution:
    decision: Decision
    verdict: Verdict | None = None
    reason: str = ""


def consent_hash(version: str = CONSENT_VERSION) -> str:
    return CONSENT_HASHES[version]


def normalize(text: str) -> str:
    """NFC + casefold, punctuation/emoji hata kar, spaces ek: tulna ke liye roop."""
    folded = unicodedata.normalize("NFC", text).casefold().replace("\u2019", "'")
    return _SPACES.sub(" ", _KEEP.sub(" ", folded)).strip()


def classify(text: str) -> Verdict:
    """Ek jawab ka label. LLM ya database kuch nahi dekhta."""
    if not text or len(text) > MAX_CHARS:
        return Verdict.AMBIGUOUS
    clean = normalize(text)
    tokens = clean.split()
    if not tokens or len(tokens) > MAX_TOKENS:
        return Verdict.AMBIGUOUS
    if _NEGATIVE_TOKENS.intersection(tokens):
        return Verdict.NEGATIVE
    if "?" in text or _HEDGE_TOKENS.intersection(tokens):
        return Verdict.AMBIGUOUS  # sawaal ya hedge: grant nahi, par inkaar bhi nahi
    if clean in _AFFIRMATIVE:
        return Verdict.AFFIRMATIVE
    return Verdict.AMBIGUOUS


def resolve(
    text: str, *, prompt_seq: int, message_seq: int, ambiguous_count: int = 0
) -> Resolution:
    """Prompt (`prompt_seq`) ke jawab (`message_seq`) par faisla."""
    if message_seq != prompt_seq + 1:
        return Resolution(Decision.STALE, reason="not_adjacent")
    verdict = classify(text)
    if verdict is Verdict.AFFIRMATIVE:
        return Resolution(Decision.GRANT, verdict)
    if verdict is Verdict.NEGATIVE:
        return Resolution(Decision.NEGATIVE, verdict, "explicit_no")
    if ambiguous_count >= 1:
        return Resolution(Decision.NEGATIVE, verdict, "second_ambiguous")
    return Resolution(Decision.CLARIFY, verdict, "first_ambiguous")
