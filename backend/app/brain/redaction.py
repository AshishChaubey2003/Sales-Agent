"""Purane messages se PII hatana (LLM context ke liye). Pure: na DB, na LLM.

Do paraton ki suraksha, sach batate hue:

1. PRIMARY (structured): jis customer message se lead capture hua, uska poora text
   history me nahi jaata; uski jagah fixed placeholder jaata hai. Ye pehchaan
   deterministic hai (capture wale turn ke assistant message ka `pii_seq` marker),
   isliye naam bhi pakka hat jaata hai, detection par nirbhar nahi.
2. SECONDARY (heuristic): baaki purane messages me email/phone ke pattern aur
   "my name is X" / "mera naam X hai" jaise self-introduction se mile naam (aur wahi
   naam baad ke messages me dobara aaye to) `[name]` ban jaate hain.

Heuristic pakka NAHI hai: lowercase naam, Devanagari naam, teesre vyakti ke naam,
"at/dot" likhe email ya bina intro wale naam pakde nahi jaate. Isliye kisi bhi
message ko "PII-free" maan lena galat hoga. Wazan: current turn ka message poora
jaata hai (LLM ko details chahiye), history me kam se kam.
"""

import re
from collections.abc import Iterable
from typing import Final

REDACTED: Final = "[redacted]"
NAME_PLACEHOLDER: Final = "[name]"
CONTACT_PLACEHOLDER: Final = "[customer shared contact details]"
PII_SEQ_KEY: Final = "pii_seq"

_LABEL: Final = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
# Dot: seedha `.` (vakya ka aakhri `.` + space nahi khaata), " . " ya (dot)/[dot]
_DOT: Final = r"(?:\.|\s\.\s|\s?(?:\(dot\)|\[dot\])\s?)"
_AT: Final = r"(?:\s*@\s*|\s?(?:\(at\)|\[at\])\s?)"
_EMAIL_IN_TEXT: Final = re.compile(
    rf"[^\s@<>()\[\]]{{1,64}}{_AT}{_LABEL}(?:{_DOT}{_LABEL})+"
)
_EMAIL_FALLBACK: Final = re.compile(r"[^\s@<>]{1,64}@[^\s@<>]{1,255}")
_PHONE_IN_TEXT: Final = re.compile(r"\+?\d[\d\s().-]{6,}\d")

# Naam nahi maane jaane wale shabd (Titlecase me bhi): bina intro wale/aam shabd.
_STOP_WORDS: Final = frozenset(
    {
        "and",
        "aur",
        "or",
        "ya",
        "from",
        "at",
        "in",
        "on",
        "of",
        "for",
        "to",
        "the",
        "a",
        "an",
        "is",
        "hai",
        "hoon",
        "hun",
        "hu",
        "ho",
        "ji",
        "interested",
        "looking",
        "ready",
        "sure",
        "fine",
        "good",
        "great",
        "happy",
        "sorry",
        "available",
        "okay",
        "ok",
        "here",
        "there",
        "calling",
        "writing",
        "contacting",
        "thinking",
        "planning",
        "trying",
        "wondering",
        "not",
        "very",
        "just",
        "also",
        "still",
        "now",
        "today",
        "tomorrow",
        "tonight",
        "yes",
        "no",
        "please",
        "thanks",
        "thank",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    }
)
_NAME_TOKEN: Final = re.compile(r"[^\W\d_][\w'’-]{1,29}")
_MAX_NAME_TOKENS: Final = 3
# Trigger ke baad naam; trigger case-insensitive, naam ka pehla akshar bada ho.
_INTRO_BEFORE: Final = re.compile(
    r"(?i:\bmy\s+name(?:\s+is|['’]s)|\bname\s*(?:is|:)|\bm(?:era|ere|eri)\s+"
    r"(?:naam|name|nam)(?:\s+hai)?|\bi\s+am|\bi['’]m|\bthis\s+is|\bcall\s+me"
    r"|\bnaam\s*(?:hai|:))\s*[:\-]?\s*"
)
_INTRO_MAIN_HOON: Final = re.compile(
    r"(?i:\b(?:main|mai|mein)\s+)(?P<name>(?:[^\W\d_][\w'’-]{1,29}\s+){1,3}?)"
    r"(?i:hoon|hun|hu)\b"
)
_NAME_BEFORE_ANGLE: Final = re.compile(
    r"((?:[^\W\d_][\w'’-]{1,29}\s+){1,3})<[^<>@\s]+@"
)


def redact_contact(text: str) -> str:
    """Email/phone jaise tukde `[redacted]`. Baki text jaisa tha waisa."""
    text = _EMAIL_IN_TEXT.sub(REDACTED, text)
    text = _EMAIL_FALLBACK.sub(REDACTED, text)
    return _PHONE_IN_TEXT.sub(REDACTED, text)


def _is_name_token(token: str) -> bool:
    return token[0].isupper() and token.casefold() not in _STOP_WORDS


def _take_names(text: str, start: int) -> list[str]:
    """`start` se lagatar Titlecase tokens (max 3); stop-word par ruk jao."""
    names: list[str] = []
    pos = start
    while len(names) < _MAX_NAME_TOKENS:
        match = _NAME_TOKEN.match(text, pos)
        if match is None or not _is_name_token(match.group()):
            break
        names.append(match.group())
        pos = match.end()
        gap = re.match(r"[^\S\n]+", text[pos:])
        if gap is None:
            break
        pos += gap.end()
    return names


def find_names(text: str) -> set[str]:
    """Self-introduction se mile naam ke tukde. Sirf pakke pattern; andaza nahi."""
    found: set[str] = set()
    for match in _INTRO_BEFORE.finditer(text):
        found.update(_take_names(text, match.end()))
    for match in _INTRO_MAIN_HOON.finditer(text):
        tokens = match.group("name").split()
        if tokens and all(_is_name_token(t) for t in tokens):
            found.update(tokens)
    for match in _NAME_BEFORE_ANGLE.finditer(text):
        tokens = match.group(1).split()[-2:]  # "Ravi Sharma <mail>": akhri do tukde
        if tokens and all(_is_name_token(t) for t in tokens):
            found.update(tokens)
    return found


def redact_names(text: str, names: Iterable[str]) -> str:
    """Pehchane hue naam (exact Titlecase/UPPER, poora shabd) `[name]` karo."""
    for name in sorted(set(names), key=len, reverse=True):
        pattern = re.compile(
            rf"(?<![\w]){'|'.join(re.escape(v) for v in {name, name.upper()})}(?![\w])"
        )
        text = pattern.sub(NAME_PLACEHOLDER, text)
    return text


def redact_history(text: str, names: Iterable[str] = ()) -> str:
    """Purane message ke liye poori heuristic chain: contact, phir naam."""
    return redact_names(redact_contact(text), names)
