"""AES-256-GCM field encryption, blind indexes and request HMACs.

Har encryption: naya 96-bit nonce (os.urandom), 128-bit tag, AAD jo tenant +
table + column + row ko bandhti hai. Isliye ek ciphertext ko doosri row/column/
table/tenant par le jaao to decrypt fail (InvalidTag). Koi plaintext fallback
nahi: galat key ya chhedi hui ciphertext par decrypt exception uthata hai.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.crypto.keys import KeyProvider

NONCE_BYTES = 12
AAD_PREFIX = b"sales-agent|v1"
_BLIND_INDEX = b"blind-index|v1"
_IDEMPOTENCY = b"idempotency|v1"
_NON_DIGITS = re.compile(r"\D")


def _aad(tenant_id: object, table: str, column: str, row_key: object) -> bytes:
    """tenant + table + column + row se authenticated data. Kabhi encrypt nahi hota,
    par decrypt par bilkul wahi hona chahiye."""
    return b"|".join(
        (
            AAD_PREFIX,
            str(tenant_id).encode(),
            table.encode(),
            column.encode(),
            str(row_key).encode(),
        )
    )


def encrypt(
    provider: KeyProvider,
    plaintext: str | bytes,
    *,
    tenant_id: object,
    table: str,
    column: str,
    row_key: object,
) -> tuple[bytes, str]:
    """(nonce||ciphertext||tag, key_id) lautata hai. key_id row ke saath store karo."""
    key_id, key = provider.current_data_key()
    data = plaintext.encode() if isinstance(plaintext, str) else plaintext
    nonce = os.urandom(NONCE_BYTES)
    sealed = AESGCM(key).encrypt(nonce, data, _aad(tenant_id, table, column, row_key))
    return nonce + sealed, key_id


def decrypt(
    provider: KeyProvider,
    blob: bytes,
    key_id: str,
    *,
    tenant_id: object,
    table: str,
    column: str,
    row_key: object,
) -> bytes:
    """Plaintext bytes. Galat key, chhedi ciphertext/tag, ya galat AAD par
    cryptography.exceptions.InvalidTag uthta hai (fail closed)."""
    if len(blob) <= NONCE_BYTES:
        raise ValueError("ciphertext is too short")
    key = provider.data_key(key_id)
    nonce, sealed = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
    return AESGCM(key).decrypt(nonce, sealed, _aad(tenant_id, table, column, row_key))


def blind_index(
    provider: KeyProvider, value: str, *, tenant_id: object
) -> tuple[bytes, str]:
    """Normalized value ka per-tenant HMAC-SHA256. (index_bytes, key_id).

    Sirf equality search ke liye. Do tenant me ek hi email ka index alag hota hai.
    """
    key_id = provider.current_index_key_id()
    key = provider.derive_index_key(key_id, tenant_id, _BLIND_INDEX)
    return hmac.new(key, value.encode(), hashlib.sha256).digest(), key_id


def request_hmac(
    provider: KeyProvider,
    canonical: str,
    *,
    tenant_id: object,
    key_id: str | None = None,
) -> tuple[bytes, str]:
    """Idempotency request fingerprint: per-tenant HMAC-SHA256 of canonical JSON.

    `key_id` None = current key; stored row ko verify karne ke liye uski key_id do.
    """
    key_id = key_id or provider.current_index_key_id()
    key = provider.derive_index_key(key_id, tenant_id, _IDEMPOTENCY)
    return hmac.new(key, canonical.encode(), hashlib.sha256).digest(), key_id


def verify_digest(left: bytes, right: bytes) -> bool:
    """Constant-time compare for HMAC/index values."""
    return hmac.compare_digest(left, right)


def normalize_email(value: str) -> str:
    return value.strip().casefold()


def normalize_phone(value: str) -> str:
    """Sirf digits; agar + se shuru tha to lag'bhag E.164. Khaali input -> ''."""
    digits = _NON_DIGITS.sub("", value)
    return f"+{digits}" if digits else ""
