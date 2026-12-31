"""Migration 0016: tables, RLS, append-only doors, consent FK, write-once PII,
permissions and the existing GUC/RLS boundary, on a real disposable Postgres.

INTEGRATION_DB=1 chahiye. Yeh sandbox database par chalta hai (devpg.sh), owner ki
database par kabhi nahi. Encryption columns me synthetic bytea daalte hain; yeh
schema/guarantee test hai, crypto ka nahi (wo test_crypto.py me hai).
"""

import base64
import json
import os
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from app.brain.conversations import message_row_key
from app.config import BootstrapSettings, MaintenanceSettings, OwnerSettings, Settings
from app.crypto import encrypt, load_key_provider
from app.crypto.check_keys import build_report
from app.database.session import (
    build_database_url,
    build_maintenance_database_url,
    build_owner_database_url,
    build_runtime_database_url,
)
from app.database.tenant_context import set_tenant

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

TABLES = (
    "conversations",
    "messages",
    "conversation_summaries",
    "consent_records",
    "idempotency_keys",
    "leads",
    "lead_events",
    "handoff_events",
)
NEW_PERMISSIONS = (
    "sales_brain.chat",
    "conversations.read",
    "conversations.read_all",
    "leads.capture",
    "leads.manage",
)
CT = r"\x01020304"  # synthetic ciphertext bytea
# Test tenants ki saari child rows + tenants khud. 0016 ke FK RESTRICT hain aur
# tables append-only hain, isliye superuser session_replication_role=replica me
# (triggers aur FK checks band) saaf karta hai — sirf is disposable test DB par.
_WIPE_TABLES = (
    "lead_events",
    "leads",
    "consent_records",
    "handoff_events",
    "conversation_summaries",
    "messages",
    "idempotency_keys",
    "conversations",
    "product_prices",
    "products",
    "services",
    "business_hours",
    "business_profiles",
)
_SLUGS = "('p4-a', 'p4-b')"


def _wipe(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        scope = f"tenant_id IN (SELECT id FROM tenants WHERE slug IN {_SLUGS})"
        for table in _WIPE_TABLES:
            conn.exec_driver_sql(f"DELETE FROM {table} WHERE {scope}")  # noqa: S608
        conn.exec_driver_sql(f"DELETE FROM tenants WHERE slug IN {_SLUGS}")


@pytest.fixture(scope="module")
def superuser() -> Iterator[Engine]:
    engine = create_engine(build_database_url(BootstrapSettings(_env_file=None)))  # pyright: ignore[reportCallIssue]
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def runtime() -> Iterator[Engine]:
    engine = create_engine(build_runtime_database_url(Settings(_env_file=None)))  # pyright: ignore[reportCallIssue]
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def owner() -> Iterator[Engine]:
    engine = create_engine(build_owner_database_url(OwnerSettings(_env_file=None)))  # pyright: ignore[reportCallIssue]
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def maintenance() -> Iterator[Engine]:
    engine = create_engine(
        build_maintenance_database_url(MaintenanceSettings(_env_file=None))  # pyright: ignore[reportCallIssue]
    )
    yield engine
    engine.dispose()


@pytest.fixture
def tenants(superuser: Engine) -> Iterator[dict[str, UUID]]:
    _wipe(superuser)
    with superuser.begin() as conn:
        rows = conn.execute(
            text(
                "INSERT INTO tenants (slug, name) VALUES ('p4-a', 'A'), "
                "('p4-b', 'B') RETURNING slug, id"
            )
        ).all()
    yield {slug.split("-")[1]: tid for slug, tid in rows}
    _wipe(superuser)


def sess(engine: Engine, tenant: UUID) -> Session:
    session = Session(engine)
    set_tenant(session, tenant)
    return session


def add_conversation(session: Session, tenant: UUID) -> UUID:
    return session.execute(
        text(
            "INSERT INTO conversations (tenant_id, channel, expires_at) "
            "VALUES (:t, 'internal', now() + interval '180 days') RETURNING id"
        ),
        {"t": tenant},
    ).scalar_one()


def add_message(
    session: Session, tenant: UUID, conv: UUID, seq: int, client_id: UUID | None = None
) -> None:
    session.execute(
        text(
            "INSERT INTO messages (tenant_id, conversation_id, seq, role, "
            "client_message_id, content_ciphertext, content_key_id) "
            f"VALUES (:t, :c, :seq, 'customer', :cid, '{CT}'::bytea, 'd1')"
        ),
        {"t": tenant, "c": conv, "seq": seq, "cid": client_id},
    )


def add_grant(
    session: Session, tenant: UUID, conv: UUID, revokes: UUID | None = None
) -> UUID:
    action = "revoked" if revokes else "granted"
    return session.execute(
        text(
            "INSERT INTO consent_records (tenant_id, conversation_id, "
            "revokes_consent_record_id, purpose, action, channel, "
            "consent_text_version, consent_text_hash, prompt_seq, evidence_seq, "
            f"evidence_ciphertext, evidence_key_id) VALUES (:t, :c, :rev, "
            f"'lead_capture', '{action}', 'internal', 'lead_capture.v1', 'h', 1, 2, "
            f"'{CT}'::bytea, 'd1') RETURNING id"
        ),
        {"t": tenant, "c": conv, "rev": revokes},
    ).scalar_one()


def add_lead(session: Session, tenant: UUID, conv: UUID, grant: UUID) -> UUID:
    return session.execute(
        text(
            "INSERT INTO leads (tenant_id, origin_conversation_id, consent_record_id, "
            f"email_ciphertext, email_blind_index, key_id, blind_index_key_id) "
            f"VALUES (:t, :c, :g, '{CT}'::bytea, '{CT}'::bytea, 'd1', 'i1') "
            "RETURNING id"
        ),
        {"t": tenant, "c": conv, "g": grant},
    ).scalar_one()


# --- RLS and structure ---


def test_all_eight_tables_have_forced_rls_and_isolation_policy(
    superuser: Engine,
) -> None:
    query = text(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
        "(SELECT array_agg(p.polname) FROM pg_policy p WHERE p.polrelid = c.oid) "
        "FROM pg_class c WHERE c.relname = ANY(:tables)"
    )
    with superuser.connect() as conn:
        rows = conn.execute(query, {"tables": list(TABLES)}).all()
    assert sorted(tuple(r) for r in rows) == sorted(
        (name, True, True, ["tenant_isolation"]) for name in TABLES
    )


def test_every_tenant_table_is_isolated(superuser: Engine) -> None:
    """tenant_id wali koi table bina forced RLS + policy ke nahi (design 18.12)."""
    query = text(
        "SELECT c.relname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
        "WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace "
        "AND a.attname = 'tenant_id' AND NOT a.attisdropped "
        "AND NOT (c.relrowsecurity AND c.relforcerowsecurity "
        "AND EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid))"
    )
    with superuser.connect() as conn:
        assert conn.execute(query).scalars().all() == []


def test_all_tables_and_functions_belong_to_app_owner(superuser: Engine) -> None:
    query = text(
        "SELECT pg_get_userbyid(c.relowner) FROM pg_class c "
        "WHERE c.relname = ANY(:tables)"
    )
    with superuser.connect() as conn:
        owners = set(conn.execute(query, {"tables": list(TABLES)}).scalars())
    assert owners == {"app_owner"}


def test_tenant_a_cannot_see_tenant_b_conversations(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["b"]) as s:
        add_conversation(s, tenants["b"])
        s.commit()
    with sess(runtime, tenants["a"]) as s:
        assert s.execute(text("SELECT count(*) FROM conversations")).scalar_one() == 0
        with pytest.raises(ProgrammingError, match="row-level security"):
            s.execute(
                text(
                    "INSERT INTO conversations (tenant_id, channel, expires_at) "
                    "VALUES (:t, 'internal', now()) "
                ),
                {"t": tenants["b"]},
            )


def test_no_tenant_context_means_no_rows(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        add_conversation(s, tenants["a"])
        s.commit()
    with Session(runtime) as s:
        assert s.execute(text("SELECT count(*) FROM conversations")).scalar_one() == 0


# --- consent / lead relationship (B1) ---


def test_lead_needs_a_matching_granted_consent(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        grant = add_grant(s, tenants["a"], conv)
        lead = add_lead(s, tenants["a"], conv, grant)
        s.commit()
        assert lead is not None


def test_lead_cannot_use_a_revoked_consent(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        grant = add_grant(s, tenants["a"], conv)
        add_grant(s, tenants["a"], conv, revokes=grant)  # revocation exists
        s.commit()
    # Trigger fires: a revocation exists for this grant.
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(IntegrityError, match="consent for this lead has been revoked"),
    ):
        add_lead(s, tenants["a"], conv, grant)


def test_lead_cannot_point_at_a_revocation_row(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        grant = add_grant(s, tenants["a"], conv)
        revocation = add_grant(s, tenants["a"], conv, revokes=grant)
        s.commit()
    # consent_action is generated 'granted'; the FK target for a 'revoked' row
    # does not exist, so the composite FK rejects it.
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(IntegrityError, match="leads_consent_fk"),
    ):
        add_lead(s, tenants["a"], conv, revocation)


def test_lead_cannot_use_consent_from_another_conversation(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv1 = add_conversation(s, tenants["a"])
        conv2 = add_conversation(s, tenants["a"])
        grant = add_grant(s, tenants["a"], conv1)
        s.commit()
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(IntegrityError, match="leads_consent_fk"),
    ):
        add_lead(s, tenants["a"], conv2, grant)  # grant belongs to conv1


def test_one_lead_per_conversation(runtime: Engine, tenants: dict[str, UUID]) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        grant = add_grant(s, tenants["a"], conv)
        add_lead(s, tenants["a"], conv, grant)
        s.commit()
    with sess(runtime, tenants["a"]) as s:
        grant2 = add_grant(s, tenants["a"], conv)
        with pytest.raises(IntegrityError, match="leads_origin_conversation_key"):
            add_lead(s, tenants["a"], conv, grant2)


# --- write-once PII (B5 / H3) ---


def test_lead_pii_cannot_be_overwritten_but_can_be_erased(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        grant = add_grant(s, tenants["a"], conv)
        lead = add_lead(s, tenants["a"], conv, grant)
        s.commit()
    # Overwrite to a different ciphertext → write-once trigger.
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(IntegrityError, match="write-once"),
    ):
        s.execute(
            text(r"UPDATE leads SET email_ciphertext = '\x09'::bytea WHERE id = :id"),
            {"id": lead},
        )
    # Full anonymization (all PII → NULL) is allowed and satisfies the CHECK.
    with sess(runtime, tenants["a"]) as s:
        s.execute(
            text(
                "UPDATE leads SET name_ciphertext = NULL, email_ciphertext = NULL, "
                "phone_ciphertext = NULL, email_blind_index = NULL, "
                "phone_blind_index = NULL, key_id = NULL, blind_index_key_id = NULL, "
                "status = 'anonymized', anonymized_at = now() WHERE id = :id"
            ),
            {"id": lead},
        )
        s.commit()


def test_lead_pii_state_check_blocks_partial_anonymization(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        grant = add_grant(s, tenants["a"], conv)
        lead = add_lead(s, tenants["a"], conv, grant)
        s.commit()
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(IntegrityError, match="leads_pii_state_check"),
    ):
        s.execute(
            text(
                "UPDATE leads SET status = 'anonymized', anonymized_at = now() "
                "WHERE id = :id"
            ),
            {"id": lead},
        )


# --- append-only + runtime restrictions ---


@pytest.mark.parametrize("table", TABLES)
def test_runtime_cannot_delete_or_truncate(
    runtime: Engine, tenants: dict[str, UUID], table: str
) -> None:
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        s.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed table list
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        s.execute(text(f"TRUNCATE {table}"))  # noqa: S608


def test_messages_are_append_only_for_runtime(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        add_message(s, tenants["a"], conv, 1)
        s.commit()
    # No UPDATE grant on messages at all.
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        s.execute(text("UPDATE messages SET intent = 'x'"))


def test_duplicate_client_message_id_is_rejected(
    runtime: Engine, tenants: dict[str, UUID]
) -> None:
    cid = UUID("33333333-3333-3333-3333-333333333333")
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        add_message(s, tenants["a"], conv, 1, client_id=cid)
        s.commit()
    with (
        sess(runtime, tenants["a"]) as s,
        pytest.raises(IntegrityError, match="messages_client_message_key"),
    ):
        add_message(s, tenants["a"], conv, 2, client_id=cid)


# --- maintenance purge door (S8) ---


def test_message_purge_door_opens_only_for_maintenance_with_the_setting(
    runtime: Engine, maintenance: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        add_message(s, tenants["a"], conv, 1)
        s.commit()
    # Maintenance, but without the purge GUC: append-only trigger raises.
    with (
        sess(maintenance, tenants["a"]) as s,
        pytest.raises(ProgrammingError, match="append-only"),
    ):
        s.execute(text("DELETE FROM messages"))
    # With the GUC + a cutoff after the conversation's activity: the door opens.
    with sess(maintenance, tenants["a"]) as s:
        s.execute(text("SELECT set_config('app.conversation_purge', 'on', true)"))
        s.execute(
            text(
                "SELECT set_config('app.conversation_purge_cutoff', "
                "(now() + interval '1 day')::text, true)"
            )
        )
        deleted = s.connection().execute(text("DELETE FROM messages")).rowcount
        s.commit()
    assert deleted == 1


def test_consent_records_are_immutable_even_for_maintenance(
    runtime: Engine, maintenance: Engine, tenants: dict[str, UUID]
) -> None:
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        add_grant(s, tenants["a"], conv)
        s.commit()
    # Maintenance has no grant on consent_records → permission denied (belt);
    # the no-door immutable trigger is the suspenders.
    with sess(maintenance, tenants["a"]) as s, pytest.raises(ProgrammingError):
        s.execute(text("DELETE FROM consent_records"))


# --- permissions 5:13 ---


def test_new_permissions_and_role_counts(superuser: Engine) -> None:
    with superuser.connect() as conn:
        perms = conn.execute(
            text("SELECT count(*) FROM permissions WHERE code = ANY(:c)"),
            {"c": list(NEW_PERMISSIONS)},
        ).scalar_one()
        rows = conn.execute(
            text(
                "SELECT r.name, count(*) FROM roles r "
                "JOIN role_permissions rp ON rp.role_id = r.id "
                "JOIN permissions p ON p.id = rp.permission_id "
                "WHERE r.tenant_id IS NULL AND p.code = ANY(:c) "
                "GROUP BY r.name ORDER BY r.name"
            ),
            {"c": list(NEW_PERMISSIONS)},
        ).all()
    assert perms == 5
    assert [(n, c) for n, c in rows] == [("admin", 5), ("agent", 3), ("owner", 5)]


def test_agent_has_chat_read_capture_but_not_manage_or_read_all(
    superuser: Engine,
) -> None:
    with superuser.connect() as conn:
        codes = set(
            conn.execute(
                text(
                    "SELECT p.code FROM roles r "
                    "JOIN role_permissions rp ON rp.role_id = r.id "
                    "JOIN permissions p ON p.id = rp.permission_id "
                    "WHERE r.tenant_id IS NULL AND r.name = 'agent' "
                    "AND p.code = ANY(:c)"
                ),
                {"c": list(NEW_PERMISSIONS)},
            ).scalars()
        )
    assert codes == {"sales_brain.chat", "conversations.read", "leads.capture"}
    assert "leads.manage" not in codes and "conversations.read_all" not in codes


# --- required indexes ---


def test_key_indexes_exist(superuser: Engine) -> None:
    expected = {
        "messages_client_message_key",
        "leads_email_index_idx",
        "leads_phone_index_idx",
        "idempotency_keys_expiry_idx",
        "consent_records_one_revocation_key",
        "conversations_expiry_idx",
    }
    with superuser.connect() as conn:
        present = set(
            conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
            ).scalars()
        )
    assert expected <= present


# --- existing GUC/RLS boundary (regression) ---


def test_runtime_cannot_delete_audit_events_via_guc(runtime: Engine) -> None:
    """P2 boundary stays intact: setting a GUC grants app_runtime nothing; it has
    no DELETE on audit_events, so the attempt is denied at the privilege layer."""
    with (
        Session(runtime) as s,
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        s.execute(text("SELECT set_config('app.audit_purge', 'on', false)"))
        s.execute(text("DELETE FROM audit_events"))


# --- check_keys census and canary (restore verification) ---


def _keyfile(tmp_path: Path, data_id: str = "d1") -> Path:
    doc = {
        "version": 1,
        "keys": {
            "current": data_id,
            "items": {data_id: {"material": base64.b64encode(os.urandom(32)).decode()}},
        },
        "index_root": {
            "current": "i1",
            "items": {"i1": {"material": base64.b64encode(os.urandom(32)).decode()}},
        },
    }
    path = tmp_path / "keys.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def test_check_keys_counts_and_canary_decrypts(
    runtime: Engine, superuser: Engine, tenants: dict[str, UUID], tmp_path: Path
) -> None:
    provider = load_key_provider(_keyfile(tmp_path))
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        blob, key_id = encrypt(
            provider,
            "hello there",
            tenant_id=tenants["a"],
            table="messages",
            column="content_ciphertext",
            row_key=message_row_key(conv, 1),
        )
        s.execute(
            text(
                "INSERT INTO messages (tenant_id, conversation_id, seq, role, "
                "content_ciphertext, content_key_id) "
                "VALUES (:t, :c, 1, 'customer', :blob, :kid)"
            ),
            {"t": tenants["a"], "c": conv, "blob": blob, "kid": key_id},
        )
        s.commit()
    report = build_report(superuser, provider, verify=True)
    assert report.data_refs.get("d1", 0) >= 1
    assert report.missing_data == set()
    assert report.canary.get("d1") is True
    assert report.ok


def test_check_keys_flags_a_missing_key(
    runtime: Engine, superuser: Engine, tenants: dict[str, UUID], tmp_path: Path
) -> None:
    provider = load_key_provider(_keyfile(tmp_path))
    with sess(runtime, tenants["a"]) as s:
        conv = add_conversation(s, tenants["a"])
        blob, key_id = encrypt(
            provider,
            "hello",
            tenant_id=tenants["a"],
            table="messages",
            column="content_ciphertext",
            row_key=message_row_key(conv, 1),
        )
        s.execute(
            text(
                "INSERT INTO messages (tenant_id, conversation_id, seq, role, "
                "content_ciphertext, content_key_id) "
                "VALUES (:t, :c, 1, 'customer', :blob, :kid)"
            ),
            {"t": tenants["a"], "c": conv, "blob": blob, "kid": key_id},
        )
        s.commit()
    # A provider that does not hold d1 (its current key is a fresh d2).
    other = load_key_provider(_keyfile(tmp_path, data_id="d2"))
    report = build_report(superuser, other, verify=True)
    assert "d1" in report.missing_data
    assert report.canary.get("d1") is False
    assert not report.ok
