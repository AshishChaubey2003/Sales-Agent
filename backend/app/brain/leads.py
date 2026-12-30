"""Lead: validation, normalization, encryption aur blind index (E-2).

Contact (naam/email/phone) pehle strict validate hota hai, phir normalize, phir har
field AES-256-GCM se encrypt (existing `crypto.encrypt`; AAD = tenant + table + column +
lead_id). Email/phone ka per-tenant blind index sirf equality search ke liye hai.
Plaintext kabhi log, audit, tool result ya assistant jawab me nahi jaata; `LeadContact`
ka repr bhi redacted hai taaki traceback me na aaye.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.crypto import (
    KeyProvider,
    blind_index,
    encrypt,
    normalize_email,
    normalize_phone,
)

NAME_MAX_CHARS: Final = 100
EMAIL_MAX_CHARS: Final = 254
PHONE_MIN_DIGITS: Final = 8
PHONE_MAX_DIGITS: Final = 15

_EMAIL = re.compile(
    r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_PHONE_CHARS = re.compile(r"^\+?[0-9\s().-]+$")
_SPACES = re.compile(r"\s+")
_EMAIL_IN_TEXT = re.compile(r"[^\s@<>]{1,64}@[^\s@<>]{1,255}")
_PHONE_IN_TEXT = re.compile(r"\+?\d[\d\s().-]{6,}\d")
REDACTED: Final = "[redacted]"


class ContactError(ValueError):
    """Contact galat hai. Message fixed hai: input ka koi hissa nahi."""


@dataclass(frozen=True)
class LeadContact:
    name: str = field(repr=False)
    email: str | None = field(default=None, repr=False)
    phone: str | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        return "LeadContact(<redacted>)"


@dataclass(frozen=True)
class EncryptedLead:
    name_ciphertext: bytes
    email_ciphertext: bytes | None
    phone_ciphertext: bytes | None
    email_blind_index: bytes | None
    phone_blind_index: bytes | None
    key_id: str
    blind_index_key_id: str


def _clean_name(value: str) -> str:
    name = _SPACES.sub(" ", unicodedata.normalize("NFC", value)).strip()
    if not name or len(name) > NAME_MAX_CHARS:
        raise ContactError("invalid name")
    if any(unicodedata.category(ch).startswith("C") for ch in name):
        raise ContactError("invalid name")
    if not any(ch.isalpha() for ch in name):
        raise ContactError("invalid name")
    return name


def _clean_email(value: str) -> str:
    email = normalize_email(unicodedata.normalize("NFC", value))
    if len(email) > EMAIL_MAX_CHARS or ".." in email or not _EMAIL.match(email):
        raise ContactError("invalid email")
    return email


def _clean_phone(value: str) -> str:
    raw = value.strip()
    if not raw or len(raw) > 40 or not _PHONE_CHARS.match(raw):
        raise ContactError("invalid phone")
    phone = normalize_phone(raw)
    digits = len(phone) - 1
    if not PHONE_MIN_DIGITS <= digits <= PHONE_MAX_DIGITS:
        raise ContactError("invalid phone")
    return phone


def validate_contact(
    name: str | None, email: str | None, phone: str | None
) -> LeadContact:
    """Naam zaroori; email ya phone me se ek zaroori. Normalized contact lautata hai."""
    if name is None:
        raise ContactError("invalid name")
    clean_name = _clean_name(name)
    clean_email = _clean_email(email) if email else None
    clean_phone = _clean_phone(phone) if phone else None
    if clean_email is None and clean_phone is None:
        raise ContactError("email or phone is required")
    return LeadContact(name=clean_name, email=clean_email, phone=clean_phone)


class CaptureLeadArgs(BaseModel):
    """`capture_lead` tool ke args. Tenant/conversation/user yahan nahi aate."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=200)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=60)

    @model_validator(mode="after")
    def _valid(self) -> "CaptureLeadArgs":
        try:
            validate_contact(self.name, self.email, self.phone)
        except ContactError:
            raise ValueError("invalid contact") from None  # input ka hissa nahi
        return self


class CaptureAck(BaseModel):
    """Tool ka result: sirf ye ki effect queue hua. Contact kabhi wapas nahi aata."""

    model_config = ConfigDict(extra="forbid")

    status: str = "pending"
    has_email: bool
    has_phone: bool


def capture_lead_handler(_context: Any, args: CaptureLeadArgs) -> CaptureAck:
    return CaptureAck(has_email=bool(args.email), has_phone=bool(args.phone))


def encrypt_lead(
    keys: KeyProvider, tenant_id: UUID, lead_id: UUID, contact: LeadContact
) -> EncryptedLead:
    """Har field alag AAD (column ke saath) se; ek row ka ek hi `key_id`."""

    def seal(column: str, value: str) -> tuple[bytes, str]:
        return encrypt(
            keys,
            value,
            tenant_id=tenant_id,
            table="leads",
            column=column,
            row_key=lead_id,
        )

    name_ct, key_id = seal("name_ciphertext", contact.name)
    email_ct = phone_ct = email_bi = phone_bi = None
    index_key = None
    if contact.email:
        email_ct, kid = seal("email_ciphertext", contact.email)
        _require_same(key_id, kid)
        email_bi, index_key = blind_index(keys, contact.email, tenant_id=tenant_id)
    if contact.phone:
        phone_ct, kid = seal("phone_ciphertext", contact.phone)
        _require_same(key_id, kid)
        phone_bi, pk = blind_index(keys, contact.phone, tenant_id=tenant_id)
        _require_same(index_key or pk, pk)
        index_key = pk
    if index_key is None:  # pragma: no cover  (validate_contact ye roakta hai)
        raise ContactError("email or phone is required")
    return EncryptedLead(
        name_ciphertext=name_ct,
        email_ciphertext=email_ct,
        phone_ciphertext=phone_ct,
        email_blind_index=email_bi,
        phone_blind_index=phone_bi,
        key_id=key_id,
        blind_index_key_id=index_key,
    )


def _require_same(left: str, right: str) -> None:
    if (
        left != right
    ):  # pragma: no cover  (key file beech me badli: turn dobara chalega)
        raise RuntimeError("key changed during one encryption")


def redact_contact(text: str) -> str:
    """Email/phone jaise tukde `[redacted]` (purane messages LLM ko aise jaate hain)."""
    return _PHONE_IN_TEXT.sub(REDACTED, _EMAIL_IN_TEXT.sub(REDACTED, text))
