"""AES-256-GCM field encryption, blind index and key management unit tests.

Synthetic keys aur synthetic data hi. Koi database, koi asli secret.
"""

import base64
import json
import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from app.brain import turn
from app.crypto import (
    blind_index,
    decrypt,
    encrypt,
    load_key_provider,
    normalize_email,
    normalize_phone,
    request_hmac,
    verify_digest,
)
from app.crypto.check_keys import AEAD_COLUMNS
from app.crypto.keys import KeyFileError, KeyProvider, KeyUnavailable

TENANT_A = "11111111-1111-1111-1111-111111111111"
TENANT_B = "22222222-2222-2222-2222-222222222222"
FIELD = {"tenant_id": TENANT_A, "table": "leads", "column": "email", "row_key": "row-1"}


def _material() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def _write_keys(path: Path, doc: dict[str, object], mode: int = 0o600) -> Path:
    path.write_text(json.dumps(doc), encoding="utf-8")
    os.chmod(path, mode)
    return path


@pytest.fixture
def keyfile(tmp_path: Path) -> Callable[..., Path]:
    def make(
        *,
        data: dict[str, str] | None = None,
        data_current: str = "d1",
        index: dict[str, str] | None = None,
        index_current: str = "i1",
        mode: int = 0o600,
    ) -> Path:
        data = data or {"d1": _material()}
        index = index or {"i1": _material()}
        doc = {
            "version": 1,
            "keys": {
                "current": data_current,
                "items": {k: {"material": v} for k, v in data.items()},
            },
            "index_root": {
                "current": index_current,
                "items": {k: {"material": v} for k, v in index.items()},
            },
        }
        return _write_keys(tmp_path / "keys.json", doc, mode)

    return make


@pytest.fixture
def provider(keyfile: Callable[..., Path]) -> KeyProvider:
    return load_key_provider(keyfile())


# --- AES-256-GCM ---


def test_round_trip(provider: KeyProvider) -> None:
    blob, key_id = encrypt(provider, "customer@example.com", **FIELD)
    assert key_id == "d1"
    assert decrypt(provider, blob, key_id, **FIELD) == b"customer@example.com"


def test_nonce_is_unique_per_operation(provider: KeyProvider) -> None:
    first, _ = encrypt(provider, "same", **FIELD)
    second, _ = encrypt(provider, "same", **FIELD)
    assert first[:12] != second[:12]  # 96-bit nonce
    assert first != second


def test_wrong_key_fails_closed(keyfile: Callable[..., Path]) -> None:
    provider = load_key_provider(keyfile(data={"d1": _material()}))
    blob, _ = encrypt(provider, "secret", **FIELD)
    other = load_key_provider(keyfile(data={"d1": _material()}))  # different material
    with pytest.raises(InvalidTag):
        decrypt(other, blob, "d1", **FIELD)


def test_modified_ciphertext_is_rejected(provider: KeyProvider) -> None:
    blob, key_id = encrypt(provider, "secret", **FIELD)
    tampered = bytearray(blob)
    tampered[20] ^= 0x01
    with pytest.raises(InvalidTag):
        decrypt(provider, bytes(tampered), key_id, **FIELD)


def test_modified_tag_is_rejected(provider: KeyProvider) -> None:
    blob, key_id = encrypt(provider, "secret", **FIELD)
    tampered = bytearray(blob)
    tampered[-1] ^= 0x01  # last byte is in the auth tag
    with pytest.raises(InvalidTag):
        decrypt(provider, bytes(tampered), key_id, **FIELD)


@pytest.mark.parametrize(
    "override",
    [
        {"row_key": "row-2"},
        {"tenant_id": TENANT_B},
        {"table": "messages"},
        {"column": "name"},
    ],
)
def test_aad_binding_rejects_moved_ciphertext(
    provider: KeyProvider, override: dict[str, str]
) -> None:
    blob, key_id = encrypt(provider, "secret", **FIELD)
    args = {**FIELD, **override}
    with pytest.raises(InvalidTag):
        decrypt(provider, blob, key_id, **args)


def test_short_ciphertext_is_rejected(provider: KeyProvider) -> None:
    with pytest.raises(ValueError, match="too short"):
        decrypt(provider, b"short", "d1", **FIELD)


# --- key management / rotation ---


def test_missing_data_key_raises(provider: KeyProvider) -> None:
    blob, _ = encrypt(provider, "secret", **FIELD)
    with pytest.raises(KeyUnavailable, match="d9"):
        decrypt(provider, blob, "d9", **FIELD)


def test_historical_key_still_decrypts_after_rotation(
    keyfile: Callable[..., Path],
) -> None:
    old = load_key_provider(keyfile(data={"d1": _material()}, data_current="d1"))
    blob, key_id = encrypt(old, "secret", **FIELD)
    assert key_id == "d1"
    # Rotate: d2 is current, but d1 is kept.
    rotated_keys = {
        "d1": base64.b64encode(old.data_key("d1")).decode(),
        "d2": _material(),
    }
    rotated = load_key_provider(keyfile(data=rotated_keys, data_current="d2"))
    assert rotated.current_data_key()[0] == "d2"
    assert decrypt(rotated, blob, "d1", **FIELD) == b"secret"
    # New writes use d2.
    _, new_id = encrypt(rotated, "fresh", **FIELD)
    assert new_id == "d2"


@pytest.mark.parametrize(
    "doc",
    [
        {"version": 1, "index_root": {"current": "i1", "items": {}}},  # no keys section
        {"keys": {"current": "d1", "items": {}}, "index_root": {}},  # empty items
        {
            "keys": {"current": "dX", "items": {"d1": {"material": _material()}}},
            "index_root": {"current": "i1", "items": {"i1": {"material": _material()}}},
        },  # current not defined
    ],
)
def test_invalid_key_file_is_rejected(tmp_path: Path, doc: dict[str, object]) -> None:
    path = _write_keys(tmp_path / "k.json", doc)
    with pytest.raises(KeyFileError):
        load_key_provider(path)


def test_bad_material_is_rejected(tmp_path: Path) -> None:
    doc: dict[str, object] = {
        "keys": {"current": "d1", "items": {"d1": {"material": "not-base64!!"}}},
        "index_root": {"current": "i1", "items": {"i1": {"material": _material()}}},
    }
    path = _write_keys(tmp_path / "k.json", doc)
    with pytest.raises(KeyFileError, match="base64"):
        load_key_provider(path)


def test_short_material_is_rejected(tmp_path: Path) -> None:
    doc: dict[str, object] = {
        "keys": {
            "current": "d1",
            "items": {"d1": {"material": base64.b64encode(os.urandom(16)).decode()}},
        },
        "index_root": {"current": "i1", "items": {"i1": {"material": _material()}}},
    }
    path = _write_keys(tmp_path / "k.json", doc)
    with pytest.raises(KeyFileError, match="32 bytes"):
        load_key_provider(path)


def test_missing_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(KeyFileError, match="does not exist"):
        load_key_provider(tmp_path / "absent.json")


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission check")
def test_group_or_world_readable_is_rejected(keyfile: Callable[..., Path]) -> None:
    with pytest.raises(KeyFileError, match="owner-only"):
        load_key_provider(keyfile(mode=0o644))


# --- blind index / HMAC ---


def test_blind_index_is_deterministic_and_per_tenant(provider: KeyProvider) -> None:
    a1, key_id = blind_index(provider, "a@x.com", tenant_id=TENANT_A)
    a2, _ = blind_index(provider, "a@x.com", tenant_id=TENANT_A)
    b1, _ = blind_index(provider, "a@x.com", tenant_id=TENANT_B)
    assert key_id == "i1"
    assert a1 == a2  # deterministic → equality search works
    assert a1 != b1  # same value, different tenant → different index
    assert verify_digest(a1, a2) and not verify_digest(a1, b1)


def test_request_hmac_differs_from_blind_index(provider: KeyProvider) -> None:
    bi, _ = blind_index(provider, "payload", tenant_id=TENANT_A)
    rh, key_id = request_hmac(provider, "payload", tenant_id=TENANT_A)
    assert key_id == "i1"
    assert bi != rh  # different purpose → different derived key


def test_missing_index_key_raises(keyfile: Callable[..., Path]) -> None:
    provider = load_key_provider(keyfile(index={"i2": _material()}, index_current="i2"))
    # Force a lookup of an id that is not present.
    with pytest.raises(KeyUnavailable, match="iX"):
        provider.derive_index_key("iX", TENANT_A, b"blind-index|v1")


# --- normalization ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("  Foo@Example.COM ", "foo@example.com"), ("A@B.io", "a@b.io")],
)
def test_normalize_email(raw: str, expected: str) -> None:
    assert normalize_email(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(" (353) 85-123 4567 ", "+353851234567"), ("", ""), ("abc", "")],
)
def test_normalize_phone(raw: str, expected: str) -> None:
    assert normalize_phone(raw) == expected


# --- no plaintext / material in errors ---


def test_errors_never_contain_plaintext_or_material(provider: KeyProvider) -> None:
    secret = "VERY-SECRET-PII-VALUE"
    blob, key_id = encrypt(provider, secret, **FIELD)
    with pytest.raises(InvalidTag) as excinfo:
        decrypt(provider, blob, key_id, **{**FIELD, "row_key": "other"})
    assert secret not in str(excinfo.value)
    material = base64.b64encode(provider.data_key("d1")).decode()
    with pytest.raises(KeyUnavailable) as kerr:
        provider.data_key("nope")
    assert material not in str(kerr.value)


def test_key_check_uses_the_same_labels_as_the_app() -> None:
    """Restore ki jaanch wahi label maange jo app likhte waqt lagati hai.

    Pehle yahan "content" tha aur app "content_ciphertext" likhti thi: sahi backup
    par bhi "FAIL" aata.
    """
    labels = {table: column for table, _, _, column, _ in AEAD_COLUMNS}
    source = Path(turn.__file__).read_text(encoding="utf-8")
    written = set(re.findall(r'table="messages",\s+column="(\w+)"', source))
    assert written == {labels["messages"]}
