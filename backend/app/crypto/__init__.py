"""Field-level encryption foundation for P4 (AES-256-GCM) and key management.

Yahan se app sirf `load_key_provider`, `KeyProvider`, encrypt/decrypt aur blind
index/HMAC helpers leta hai. Key material kabhi logs ya exceptions me nahi jata.
"""

from app.crypto.fields import (
    blind_index,
    decrypt,
    encrypt,
    normalize_email,
    normalize_phone,
    request_hmac,
    verify_digest,
)
from app.crypto.keys import (
    KeyFileError,
    KeyProvider,
    KeyUnavailable,
    load_key_provider,
)

__all__ = [
    "KeyFileError",
    "KeyProvider",
    "KeyUnavailable",
    "blind_index",
    "decrypt",
    "encrypt",
    "load_key_provider",
    "normalize_email",
    "normalize_phone",
    "request_hmac",
    "verify_digest",
]
