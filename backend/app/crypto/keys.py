"""Key file parsing, validation and per-tenant key derivation.

Key file (JSON) repo ke BAHAR rehti hai; Docker me read-only mount hoti hai. Shakl:

    {
      "version": 1,
      "keys":       {"current": "d1", "items": {"d1": {"material": "<b64 32B>"}}},
      "index_root": {"current": "i1", "items": {"i1": {"material": "<b64 32B>"}}}
    }

`keys` se data keys (AES-256-GCM) aathe hain; `index_root` se blind-index aur
request-HMAC ke per-tenant keys HKDF se nikalte hain. Dono alag hain: ek encryption,
doosra sirf index/HMAC. Key material kabhi print/log nahi hota.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

logger = logging.getLogger("app.crypto")

KEY_BYTES = 32  # AES-256 aur HKDF root dono 32 byte.


class KeyUnavailable(Exception):
    """Maangi gayi key file me nahi. Message me kabhi key material nahi hota."""


class KeyFileError(Exception):
    """Key file maujood nahi, padhi nahi ja sakti, ya galat shakl ki hai."""


@dataclass(frozen=True)
class KeyProvider:
    """Loaded key material. Banane ke baad badalta nahi.

    Ismein raw bytes hain, isliye ise kabhi log ya serialize mat karo.
    """

    data_current: str
    _data: dict[str, bytes]
    index_current: str
    _index: dict[str, bytes]

    def current_data_key(self) -> tuple[str, bytes]:
        return self.data_current, self._data[self.data_current]

    def data_key(self, key_id: str) -> bytes:
        try:
            return self._data[key_id]
        except KeyError:
            raise KeyUnavailable(
                f"data key {key_id!r} is not in the key file"
            ) from None

    def current_index_key_id(self) -> str:
        return self.index_current

    def derive_index_key(self, key_id: str, tenant_id: object, purpose: bytes) -> bytes:
        """index_root ki key se ek tenant + purpose ke liye HKDF-SHA256 key.

        Alag tenant ya alag purpose (blind-index vs idempotency) ki key kabhi
        ek jaisi nahi, kyunki info me dono bandhe hain.
        """
        root = self._index.get(key_id)
        if root is None:
            raise KeyUnavailable(f"index key {key_id!r} is not in the key file")
        info = purpose + b"|" + str(tenant_id).encode()
        return HKDF(
            algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=info
        ).derive(root)

    def data_key_ids(self) -> frozenset[str]:
        return frozenset(self._data)

    def index_key_ids(self) -> frozenset[str]:
        return frozenset(self._index)


def _check_permissions(path: Path) -> None:
    """POSIX par sirf owner padhe (0600 jaisa). Windows par ek warning, phir chhodo."""
    if os.name == "nt":  # pragma: no cover - Windows host, sandbox POSIX hai
        logger.warning(
            "key file permission check skipped on Windows; ensure owner-only NTFS ACL"
        )
        return
    mode = path.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise KeyFileError(
            "key file is group- or world-accessible; set owner-only permissions (0600)"
        )


def _section(doc: dict[str, object], name: str) -> tuple[str, dict[str, bytes]]:
    raw = doc.get(name)
    if not isinstance(raw, dict):
        raise KeyFileError(f"key file section {name!r} is missing or malformed")
    items = raw.get("items")
    current = raw.get("current")
    if not isinstance(items, dict) or not isinstance(current, str):
        raise KeyFileError(f"key file section {name!r} needs 'current' and 'items'")
    materials: dict[str, bytes] = {}
    for key_id, entry in items.items():
        if not isinstance(entry, dict) or "material" not in entry:
            raise KeyFileError(f"key {key_id!r} has no material")
        try:
            material = base64.b64decode(str(entry["material"]), validate=True)
        except (binascii.Error, ValueError):
            raise KeyFileError(f"key {key_id!r} material is not valid base64") from None
        if len(material) != KEY_BYTES:
            raise KeyFileError(f"key {key_id!r} must be {KEY_BYTES} bytes")
        materials[key_id] = material
    if current not in materials:
        raise KeyFileError(f"section {name!r} current key {current!r} is not defined")
    return current, materials


def load_key_provider(path: Path) -> KeyProvider:
    """Key file padho aur jaancho. Fail closed: galti par KeyFileError, 503 ka aadhaar.

    Koi plaintext fallback nahi. Error message me path ya material nahi hota.
    """
    if not path.exists():
        raise KeyFileError("key file does not exist")
    if not path.is_file():
        raise KeyFileError("key file path is not a regular file")
    _check_permissions(path)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise KeyFileError("key file could not be read or parsed") from None
    if not isinstance(doc, dict):
        raise KeyFileError("key file must be a JSON object")
    data_current, data = _section(doc, "keys")
    index_current, index = _section(doc, "index_root")
    return KeyProvider(
        data_current=data_current,
        _data=data,
        index_current=index_current,
        _index=index,
    )
