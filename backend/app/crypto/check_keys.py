"""Key census and restore verification. `python -m app.crypto.check_keys [--verify]`.

Default: har key-id column me kaun si key ids hain aur kitni rows, aur key file me
kaun si missing hai. `--verify`: har referenced data key ke liye ek row ka canary
decrypt (tag + AAD jaanch), aur index keys ki maujoodgi. Sirf key ids, ginti aur
pass/fail chhapta hai: kabhi key material, plaintext ya ciphertext nahi.

Sirf padhta hai (SELECT). Owner ke operator ke liye; restore ke baad gate.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field

from sqlalchemy import Engine, create_engine, text

from app.config import BootstrapSettings
from app.crypto.fields import decrypt
from app.crypto.keys import KeyFileError, KeyProvider, load_key_provider
from app.database.session import build_database_url

# (table, key_id_column, ciphertext_column, aad_column, row_key SQL) for AEAD columns.
AEAD_COLUMNS = (
    (
        "messages",
        "content_key_id",
        "content_ciphertext",
        # Wahi naam jisse app encrypt karti hai (app/brain/turn.py).
        "content_ciphertext",
        "conversation_id::text || '|' || seq::text",
    ),
    (
        "conversation_summaries",
        "summary_key_id",
        "summary_ciphertext",
        "summary",
        "id::text",
    ),
    (
        "consent_records",
        "evidence_key_id",
        "evidence_ciphertext",
        "evidence",
        "id::text",
    ),
    ("leads", "key_id", "email_ciphertext", "email", "id::text"),
)
# index-root keys: sirf maujoodgi dekhte hain (HMAC, decrypt nahi hota).
INDEX_COLUMNS = (
    ("leads", "blind_index_key_id"),
    ("idempotency_keys", "request_hmac_key_id"),
)


@dataclass
class KeyReport:
    data_refs: dict[str, int] = field(default_factory=dict)
    index_refs: dict[str, int] = field(default_factory=dict)
    missing_data: set[str] = field(default_factory=set)
    missing_index: set[str] = field(default_factory=set)
    canary: dict[str, bool] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return (
            not self.missing_data
            and not self.missing_index
            and all(self.canary.values())
        )


def _census(engine: Engine) -> tuple[dict[str, int], dict[str, int]]:
    data: dict[str, int] = {}
    index: dict[str, int] = {}
    with engine.connect() as conn:
        for table, key_col, *_ in AEAD_COLUMNS:
            rows = conn.execute(
                text(
                    f"SELECT {key_col}, count(*) FROM {table} "  # nosec B608  # noqa: S608
                    f"WHERE {key_col} IS NOT NULL GROUP BY {key_col}"
                )
            ).all()
            for key_id, count in rows:
                data[key_id] = data.get(key_id, 0) + int(count)
        for table, key_col in INDEX_COLUMNS:
            rows = conn.execute(
                text(
                    f"SELECT {key_col}, count(*) FROM {table} "  # nosec B608  # noqa: S608
                    f"WHERE {key_col} IS NOT NULL GROUP BY {key_col}"
                )
            ).all()
            for key_id, count in rows:
                index[key_id] = index.get(key_id, 0) + int(count)
    return data, index


def _canary(
    engine: Engine, provider: KeyProvider, key_ids: set[str]
) -> dict[str, bool]:
    """Har data key ke liye ek row decrypt karke dekho. Plaintext nahi chhodte."""
    result: dict[str, bool] = {}
    with engine.connect() as conn:
        for key_id in sorted(key_ids):
            ok = False
            for table, key_col, ct_col, aad_col, row_key in AEAD_COLUMNS:
                row = conn.execute(
                    text(
                        f"SELECT tenant_id, {row_key} AS rk, {ct_col} AS ct "  # nosec B608  # noqa: S608
                        f"FROM {table} WHERE {key_col} = :k AND {ct_col} IS NOT NULL "
                        "LIMIT 1"
                    ),
                    {"k": key_id},
                ).one_or_none()
                if row is None:
                    continue
                try:
                    decrypt(
                        provider,
                        bytes(row.ct),
                        key_id,
                        tenant_id=row.tenant_id,
                        table=table,
                        column=aad_col,
                        row_key=row.rk,
                    )
                    ok = True
                except Exception:  # noqa: BLE001 - any failure is a failed canary
                    ok = False
                break
            result[key_id] = ok
    return result


def build_report(engine: Engine, provider: KeyProvider, *, verify: bool) -> KeyReport:
    data_refs, index_refs = _census(engine)
    report = KeyReport(data_refs=data_refs, index_refs=index_refs)
    report.missing_data = set(data_refs) - provider.data_key_ids()
    report.missing_index = set(index_refs) - provider.index_key_ids()
    if verify:
        present = set(data_refs) & provider.data_key_ids()
        report.canary = _canary(engine, provider, present)
        for key_id in report.missing_data:
            report.canary[key_id] = False
    return report


def _print(report: KeyReport, *, verify: bool) -> None:
    print("data key references:")
    for key_id in sorted(report.data_refs):
        print(f"  {key_id}: {report.data_refs[key_id]} rows")
    print("index key references:")
    for key_id in sorted(report.index_refs):
        print(f"  {key_id}: {report.index_refs[key_id]} rows")
    if report.missing_data:
        print(f"MISSING data keys: {', '.join(sorted(report.missing_data))}")
    if report.missing_index:
        print(f"MISSING index keys: {', '.join(sorted(report.missing_index))}")
    if verify:
        print("canary decrypt:")
        for key_id in sorted(report.canary):
            print(f"  {key_id}: {'pass' if report.canary[key_id] else 'FAIL'}")
    print("status:", "ok" if report.ok else "FAIL")


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI wrapper
    parser = argparse.ArgumentParser(description="key census / restore verification")
    parser.add_argument(
        "--verify", action="store_true", help="canary decrypt each referenced data key"
    )
    args = parser.parse_args(argv)
    settings = BootstrapSettings()  # pyright: ignore[reportCallIssue]
    from app.config import Settings

    app_settings = Settings()  # pyright: ignore[reportCallIssue]
    if app_settings.data_keys_file is None:
        print("DATA_KEYS_FILE is not set", file=sys.stderr)
        return 2
    try:
        provider = load_key_provider(app_settings.data_keys_file)
    except KeyFileError as error:
        print(f"key file error: {error}", file=sys.stderr)
        return 2
    engine = create_engine(build_database_url(settings))
    try:
        report = build_report(engine, provider, verify=args.verify)
    finally:
        engine.dispose()
    _print(report, verify=args.verify)
    return 0 if report.ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
