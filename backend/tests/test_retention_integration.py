"""R6: retention jobs (conversations, leads, idempotency), asli Postgres 16 par.

INTEGRATION_DB=1 chahiye. Sandbox/CI ka disposable database, owner ka kabhi nahi.
Seed superuser se hota hai (explicit purane timestamps ke saath), kaam app_maintenance
engine se: yani wahi role, wahi RLS, wahi trigger doors jo production me honge.
"""

import logging
import os
import threading
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.config import BootstrapSettings, MaintenanceSettings, Settings
from app.database import (
    purge_conversations,
    purge_idempotency,
    purge_leads,
    retention,
)
from app.database.retention import Params, RetentionError, TenantResult
from app.database.session import (
    build_database_url,
    build_maintenance_database_url,
    build_runtime_database_url,
)
from app.database.tenant_context import set_tenant

pytestmark = pytest.mark.skipif(
    os.environ.get("INTEGRATION_DB") != "1",
    reason="needs a real Postgres (set INTEGRATION_DB=1)",
)

CT = r"\x5349474e414c"  # bytes "SIGNAL": ek pehchaanne layak synthetic ciphertext
SLUGS = "('r6-a', 'r6-b')"
WIPE = (
    "lead_events",
    "leads",
    "consent_records",
    "handoff_events",
    "conversation_summaries",
    "messages",
    "idempotency_keys",
    "conversations",
    "audit_events",
    "tenant_settings",
)


def wipe(engine: Engine) -> None:
    """Disposable test DB: triggers/FK band karke sirf r6 tenants ki rows hatao."""
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        scope = f"tenant_id IN (SELECT id FROM tenants WHERE slug IN {SLUGS})"
        for table in WIPE:
            conn.exec_driver_sql(f"DELETE FROM {table} WHERE {scope}")  # noqa: S608
        conn.exec_driver_sql(f"DELETE FROM tenants WHERE slug IN {SLUGS}")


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
def maintenance() -> Iterator[Engine]:
    settings = MaintenanceSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    engine = create_engine(build_maintenance_database_url(settings), pool_size=8)
    yield engine
    engine.dispose()


@pytest.fixture
def tenants(superuser: Engine) -> Iterator[tuple[UUID, UUID]]:
    wipe(superuser)
    with superuser.begin() as conn:
        ids = list(
            conn.execute(
                text(
                    "INSERT INTO tenants (slug, name) VALUES ('r6-a', 'A'), "
                    "('r6-b', 'B') RETURNING id"
                )
            ).scalars()
        )
        conn.execute(
            text("INSERT INTO tenant_settings (tenant_id) VALUES (:a), (:b)"),
            {"a": ids[0], "b": ids[1]},
        )
    yield ids[0], ids[1]
    wipe(superuser)


# --- seed helpers (superuser) ---


def conversation(
    conn: Any,
    tenant: UUID,
    age_days: float,
    *,
    status: str = "active",
    lease: bool = False,
    messages: int = 2,
) -> UUID:
    cid = conn.execute(
        text(
            "INSERT INTO conversations (tenant_id, channel, status, expires_at, "
            "last_activity_at, turn_lease_id, turn_lease_until) VALUES (:t, "
            "'internal', :s, now() + interval '30 days', "
            "now() - make_interval(secs => :age * 86400), "
            "CASE WHEN :lease THEN gen_random_uuid() END, "
            "CASE WHEN :lease THEN now() + interval '1 minute' END) RETURNING id"
        ),
        {"t": tenant, "s": status, "age": age_days, "lease": lease},
    ).scalar_one()
    for seq in range(1, messages + 1):
        conn.execute(
            text(
                "INSERT INTO messages (tenant_id, conversation_id, seq, role, "
                f"content_ciphertext, content_key_id) VALUES (:t, :c, :n, 'customer', "
                f"'{CT}'::bytea, 'd1')"
            ),
            {"t": tenant, "c": cid, "n": seq},
        )
    return cid


def children(conn: Any, tenant: UUID, conv: UUID) -> None:
    conn.execute(
        text(
            "INSERT INTO conversation_summaries (tenant_id, conversation_id, "
            "up_to_seq, summary_ciphertext, summary_key_id, model) VALUES "
            f"(:t, :c, 1, '{CT}'::bytea, 'd1', 'm')"
        ),
        {"t": tenant, "c": conv},
    )
    conn.execute(
        text(
            "INSERT INTO handoff_events (tenant_id, conversation_id, reason) "
            "VALUES (:t, :c, 'customer_request')"
        ),
        {"t": tenant, "c": conv},
    )


def lead(conn: Any, tenant: UUID, age_days: float, *, events: int = 1) -> UUID:
    conv = conversation(conn, tenant, 1, messages=0)
    grant = conn.execute(
        text(
            "INSERT INTO consent_records (tenant_id, conversation_id, purpose, "
            "action, channel, consent_text_version, consent_text_hash, prompt_seq, "
            "evidence_seq, evidence_ciphertext, evidence_key_id) VALUES (:t, :c, "
            "'lead_capture', 'granted', 'internal', 'v1', 'h', 1, 2, "
            f"'{CT}'::bytea, 'd1') RETURNING id"
        ),
        {"t": tenant, "c": conv},
    ).scalar_one()
    lid = conn.execute(
        text(
            "INSERT INTO leads (tenant_id, origin_conversation_id, "
            "consent_record_id, name_ciphertext, email_ciphertext, "
            "email_blind_index, key_id, blind_index_key_id, created_at) VALUES "
            f"(:t, :c, :g, '{CT}'::bytea, '{CT}'::bytea, '{CT}'::bytea, 'd1', "
            "'i1', now() - make_interval(secs => :age * 86400)) RETURNING id"
        ),
        {"t": tenant, "c": conv, "g": grant, "age": age_days},
    ).scalar_one()
    for _ in range(events):
        conn.execute(
            text(
                "INSERT INTO lead_events (tenant_id, lead_id, event_type, "
                "actor_type) VALUES (:t, :l, 'created', 'system')"
            ),
            {"t": tenant, "l": lid},
        )
    return lid


def anonymized_lead(conn: Any, tenant: UUID, anonymized_days_ago: float) -> UUID:
    """Pehle se anonymized lead (aur uska ek event), anonymized_at purana."""
    lid = lead(conn, tenant, 900, events=1)
    conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
    conn.execute(
        text(
            "UPDATE leads SET name_ciphertext = NULL, email_ciphertext = NULL, "
            "email_blind_index = NULL, key_id = NULL, blind_index_key_id = NULL, "
            "status = 'anonymized', anonymized_at = now() - make_interval(secs => "
            ":d * 86400) WHERE id = :l"
        ),
        {"d": anonymized_days_ago, "l": lid},
    )
    return lid


def idem(conn: Any, tenant: UUID, conv: UUID, *, expired: bool, n: int = 1) -> None:
    for _ in range(n):
        conn.execute(
            text(
                "INSERT INTO idempotency_keys (tenant_id, scope, key, "
                "conversation_id, request_hmac, request_hmac_key_id, status, "
                "lease_id, lease_until, customer_seq, expires_at) VALUES (:t, "
                f"'message_send', gen_random_uuid(), :c, '{CT}'::bytea, 'h1', "
                "'in_progress', gen_random_uuid(), now() + interval '1 minute', 1, "
                "CASE WHEN :e THEN now() - interval '1 hour' "
                "ELSE now() + interval '1 hour' END)"
            ),
            {"t": tenant, "c": conv, "e": expired},
        )


def scalar(engine: Engine, sql: str, **params: Any) -> Any:
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def purged(engine: Engine, conv: UUID) -> bool:
    return (
        scalar(engine, "SELECT status FROM conversations WHERE id = :i", i=conv)
        == "purged"
    )


def count(engine: Engine, table: str, tenant: UUID, where: str = "true") -> int:
    return int(
        scalar(
            engine,
            f"SELECT count(*) FROM {table} WHERE tenant_id = :t AND {where}",  # noqa: S608
            t=tenant,
        )
    )


def audit(engine: Engine, tenant: UUID, action: str) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        return [
            r[0]
            for r in conn.execute(
                text(
                    "SELECT detail FROM audit_events WHERE tenant_id = :t "
                    "AND action = :a ORDER BY id"
                ),
                {"t": tenant, "a": action},
            )
        ]


def audit_rows(engine: Engine, tenant: UUID, action: str) -> list[dict[str, Any]]:
    """(resource_id, outcome, request_id, detail) rows, atomicity check ke liye."""
    with engine.connect() as conn:
        return [
            dict(r._mapping)
            for r in conn.execute(
                text(
                    "SELECT resource_id, outcome, request_id, detail FROM audit_events "
                    "WHERE tenant_id = :t AND action = :a ORDER BY id"
                ),
                {"t": tenant, "a": action},
            )
        ]


# --- conversations ---


def test_old_conversation_content_is_purged_and_stub_kept(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    with superuser.begin() as conn:
        old = conversation(conn, a, 200, status="closed")
        children(conn, a, old)
        young = conversation(conn, a, 10)
        children(conn, a, young)
    run = purge_conversations.purge(maintenance, apply=True)
    assert (run.examined, run.processed, run.deleted, run.skipped, run.failed) == (
        1,
        1,
        4,
        0,
        0,
    )
    assert purged(superuser, old)
    row = superuser.connect().execute(
        text(
            "SELECT purged_at IS NOT NULL, ended_at IS NULL, turn_lease_id "
            "FROM conversations WHERE id = :i"
        ),
        {"i": old},
    )
    assert tuple(row.one()) == (True, True, None)
    for table in ("messages", "conversation_summaries", "handoff_events"):
        assert count(superuser, table, a, f"conversation_id = '{old}'") == 0
        assert count(superuser, table, a, f"conversation_id = '{young}'") > 0
    assert not purged(superuser, young)


def test_boundary_is_strict_and_per_tenant_retention_applies(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    with superuser.begin() as conn:
        conn.execute(
            text(
                "UPDATE tenant_settings SET retention_messages_days = 30 "
                "WHERE tenant_id = :b"
            ),
            {"b": b},
        )
        just_inside = conversation(conn, a, 180 - 1 / 1440)  # 1 minute under
        just_outside = conversation(conn, a, 180 + 1 / 1440)
        b_old = conversation(conn, b, 60)  # a ke liye jawan, b ke liye purani
        a_same_age = conversation(conn, a, 60)
    purge_conversations.purge(maintenance, apply=True)
    assert not purged(superuser, just_inside)
    assert purged(superuser, just_outside)
    assert purged(superuser, b_old)
    assert not purged(superuser, a_same_age)


@pytest.mark.parametrize("zone", ["UTC", "Pacific/Kiritimati", "America/New_York"])
def test_session_time_zone_does_not_move_the_cutoff(
    superuser: Engine, tenants: tuple[UUID, UUID], zone: str
) -> None:
    a, _ = tenants
    engine = create_engine(
        build_maintenance_database_url(MaintenanceSettings(_env_file=None)),  # pyright: ignore[reportCallIssue]
        connect_args={"options": f"-c timezone={zone}"},
    )
    try:
        with superuser.begin() as conn:
            inside = conversation(conn, a, 179.9)
            outside = conversation(conn, a, 180.1)
        purge_conversations.purge(engine, apply=True)
    finally:
        engine.dispose()
    assert not purged(superuser, inside)
    assert purged(superuser, outside)


def test_all_old_statuses_are_purged_recent_active_never(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        old = {
            s: conversation(conn, a, 400, status=s)
            for s in ("active", "closed", "handed_off")
        }
        live = conversation(conn, a, 0.01)  # abhi abhi ki active conversation
    purge_conversations.purge(maintenance, apply=True)
    assert all(purged(superuser, c) for c in old.values())
    assert not purged(superuser, live)
    assert count(superuser, "messages", a, f"conversation_id = '{live}'") == 2


def test_conversation_with_a_turn_in_progress_is_skipped(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        busy = conversation(conn, a, 300)
        free = conversation(conn, a, 300)
    # Chalta turn conversation row ko FOR UPDATE se lock rakhta hai.
    holder = superuser.connect()
    trans = holder.begin()
    holder.execute(
        text("SELECT id FROM conversations WHERE id = :i FOR UPDATE"), {"i": busy}
    )
    try:
        run = purge_conversations.purge(maintenance, apply=True)
        assert (run.processed, run.skipped, run.failed) == (1, 1, 0)
        assert not purged(superuser, busy)
        assert purged(superuser, free)
        assert count(superuser, "messages", a, f"conversation_id = '{busy}'") == 2
    finally:
        trans.rollback()
        holder.close()
    # Turn khatam: agli run ab ise purge kar deti hai.
    assert purge_conversations.purge(maintenance, apply=True).processed == 1
    assert purged(superuser, busy)


def test_activity_after_selection_protects_the_conversation(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        woke = conversation(conn, a, 1)  # ab jawan hai (selection ke baad activity)
    cutoff = scalar(superuser, "SELECT now() - interval '180 days'")
    outcome = purge_conversations._purge_one(
        maintenance, a, woke, cutoff, Params(True, 100, 100, "r"), 180
    )
    assert outcome is None
    assert count(superuser, "messages", a, f"conversation_id = '{woke}'") == 2


def test_dry_run_changes_nothing_and_counts(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        old = conversation(conn, a, 300)
    run = purge_conversations.purge(maintenance, apply=False)
    assert (run.examined, run.processed, run.deleted) == (1, 0, 0)
    assert not purged(superuser, old)
    assert audit(superuser, a, "conversations.purge") == []


def test_repeated_run_is_idempotent_and_records_once_per_conversation(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conversation(conn, a, 300)
    first = purge_conversations.purge(maintenance, apply=True)
    second = purge_conversations.purge(maintenance, apply=True)
    assert (first.processed, second.examined, second.processed) == (1, 0, 0)
    rows = audit_rows(superuser, a, "conversations.purge")
    assert len(rows) == 1  # retry ne duplicate record nahi banaya
    assert rows[0]["outcome"] == "success"
    assert set(rows[0]["detail"]) >= {"cutoff", "retention_days", "deleted"}
    assert rows[0]["detail"]["deleted"]["messages"] == 2
    assert "content" not in str(rows[0]["detail"])


def test_failed_conversation_rolls_back_and_run_recovers(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        first = conversation(conn, a, 300)
        second = conversation(conn, a, 301)
    monkeypatch.setattr(purge_conversations, "MARK_PURGED", "UPDATE nope SET x = 1")
    run = purge_conversations.purge(maintenance, apply=True)
    assert (run.processed, run.failed) == (0, 2)
    # Delete aur stub update ek transaction the: kuch aadha nahi bacha.
    for conv in (first, second):
        assert not purged(superuser, conv)
        assert count(superuser, "messages", a, f"conversation_id = '{conv}'") == 2
    # Kaam fail hua to koi success record nahi; sirf ek failure record (alag tx me).
    rows = audit_rows(superuser, a, "conversations.purge")
    assert [r["outcome"] for r in rows] == ["failure"]
    assert rows[0]["detail"]["failed"] == 2
    monkeypatch.undo()
    recovered = purge_conversations.purge(maintenance, apply=True)
    assert recovered.processed == 2
    assert purged(superuser, first) and purged(superuser, second)
    ok = [
        r
        for r in audit_rows(superuser, a, "conversations.purge")
        if r["outcome"] == "success"
    ]
    assert {r["resource_id"] for r in ok} == {str(first), str(second)}


def test_tenant_a_cannot_purge_tenant_b(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    with superuser.begin() as conn:
        b_old = conversation(conn, b, 300)
    cutoff = scalar(superuser, "SELECT now() - interval '180 days'")
    # a ke context me b ki conversation dikhti hi nahi.
    outcome = purge_conversations._purge_one(
        maintenance, a, b_old, cutoff, Params(True, 100, 100, "r"), 180
    )
    assert outcome is None
    assert not purged(superuser, b_old)
    # Raw delete bhi a ke context me b ki rows ko nahi chhoo sakta.
    with Session(maintenance) as session:
        set_tenant(session, a)
        session.execute(text("SELECT set_config('app.conversation_purge', 'on', true)"))
        session.execute(
            text(
                "SELECT set_config('app.conversation_purge_cutoff', '2100-01-01', true)"
            )
        )
        gone = (
            session.connection()
            .execute(
                text("DELETE FROM messages WHERE conversation_id = :c"), {"c": b_old}
            )
            .rowcount
        )
        session.rollback()
    assert gone == 0


def test_consent_leads_and_foreign_keys_survive_conversation_purge(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        lid = lead(conn, a, 10)
        conn.execute(
            text(
                "UPDATE conversations SET last_activity_at = now() - interval "
                "'400 days' WHERE tenant_id = :t"
            ),
            {"t": a},
        )
    consent_before = count(superuser, "consent_records", a)
    purge_conversations.purge(maintenance, apply=True)
    assert count(superuser, "consent_records", a) == consent_before == 1
    assert count(superuser, "leads", a, f"id = '{lid}' AND status = 'new'") == 1
    orphans = scalar(
        superuser,
        "SELECT count(*) FROM leads l LEFT JOIN conversations c ON "
        "c.tenant_id = l.tenant_id AND c.id = l.origin_conversation_id "
        "WHERE c.id IS NULL",
    )
    assert orphans == 0


def test_max_per_tenant_bounds_a_run_and_next_run_continues(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        for _ in range(5):
            conversation(conn, a, 300, messages=1)
    first = purge_conversations.purge(maintenance, apply=True, max_per_tenant=3)
    assert first.processed == 3
    assert purge_conversations.purge(maintenance, apply=True).processed == 2


def test_concurrent_conversation_workers_purge_each_once(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        for _ in range(12):
            conversation(conn, a, 300, messages=3)
    results: list[Any] = []

    def worker() -> None:
        results.append(purge_conversations.purge(maintenance, apply=True, batch=2))

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.processed for r in results) == 12
    assert sum(r.failed for r in results) == 0
    assert count(superuser, "messages", a) == 0
    assert count(superuser, "conversations", a, "status = 'purged'") == 12


# --- leads ---


def test_lead_is_anonymized_with_no_pii_left_and_event_written(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        old = lead(conn, a, 366)
        young = lead(conn, a, 364)
    run = purge_leads.purge(maintenance, apply=True)
    assert (run.processed, run.failed) == (1, 0)
    row = (
        superuser.connect()
        .execute(
            text(
                "SELECT status, anonymized_at IS NOT NULL, name_ciphertext, "
                "email_ciphertext, phone_ciphertext, email_blind_index, "
                "phone_blind_index, key_id, blind_index_key_id FROM leads WHERE id = :i"
            ),
            {"i": old},
        )
        .one()
    )
    assert tuple(row) == ("anonymized", True, None, None, None, None, None, None, None)
    events = superuser.connect().execute(
        text(
            "SELECT event_type, actor_type FROM lead_events WHERE lead_id = :i "
            "ORDER BY id"
        ),
        {"i": old},
    )
    assert [tuple(e) for e in events] == [
        ("created", "system"),
        ("anonymized", "maintenance"),
    ]
    assert count(superuser, "leads", a, f"id = '{young}' AND status = 'new'") == 1
    assert count(superuser, "consent_records", a) == 2  # kabhi nahi hatta
    # Plaintext bhi kahin nahi: poori lead row me pehchaan wala synthetic data nahi.
    leftover = scalar(
        superuser,
        "SELECT count(*) FROM leads WHERE id = :i AND leads::text ILIKE '%5349474e%'",
        i=old,
    )
    assert leftover == 0
    assert sum(r["count"] for r in audit(superuser, a, "leads.anonymize")) == 1


def test_lead_boundary_is_strict_in_any_time_zone(
    superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    engine = create_engine(
        build_maintenance_database_url(MaintenanceSettings(_env_file=None)),  # pyright: ignore[reportCallIssue]
        connect_args={"options": "-c timezone=Pacific/Kiritimati"},
    )
    try:
        with superuser.begin() as conn:
            outside = lead(conn, a, 365 + 1 / 1440)
            inside = lead(conn, a, 365 - 1 / 1440)
        purge_leads.purge(engine, apply=True)
    finally:
        engine.dispose()
    status = "SELECT status FROM leads WHERE id = :i"
    assert scalar(superuser, status, i=outside) == "anonymized"
    assert scalar(superuser, status, i=inside) == "new"


def test_retention_uses_fixed_days_so_leap_years_cannot_shift_it(
    superuser: Engine,
) -> None:
    # 2024 leap year: 365 *din* pehle 1 March 2024 = 2 March 2023 (366 calendar din).
    shifted = scalar(
        superuser,
        "SELECT (timestamptz '2024-03-01 00:00+00' - interval '365 days')::text",
    )
    assert shifted.startswith("2023-03-02")
    assert purge_leads.LEAD_RETENTION_DAYS == purge_leads.EVENT_RETENTION_DAYS == 365
    for sql in (purge_leads.ANONYMIZE_BATCH, purge_leads.DELETE_EVENTS):
        assert "interval '365 days'" in sql


def test_lead_events_deleted_only_365_days_after_anonymization(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        long_ago = anonymized_lead(conn, a, 400)
        recent = anonymized_lead(conn, a, 100)
        live = lead(conn, a, 10)
    run = purge_leads.purge(maintenance, apply=True)
    assert run.deleted == 1
    left = "SELECT count(*) FROM lead_events WHERE lead_id = :i"
    assert scalar(superuser, left, i=long_ago) == 0
    assert scalar(superuser, left, i=recent) == 1
    assert scalar(superuser, left, i=live) == 1
    assert sum(r["count"] for r in audit(superuser, a, "lead_events.purge")) == 1


def test_lead_job_is_idempotent_and_tenant_scoped(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    with superuser.begin() as conn:
        a_old = lead(conn, a, 500)
        b_old = lead(conn, b, 500)
    result = TenantResult(a)
    purge_leads._anonymize(maintenance, result, Params(True, 10, 10, "r"))
    assert result.processed == 1
    assert scalar(superuser, "SELECT status FROM leads WHERE id = :i", i=a_old) == (
        "anonymized"
    )
    assert scalar(superuser, "SELECT status FROM leads WHERE id = :i", i=b_old) == "new"
    purge_leads.purge(maintenance, apply=True)
    again = purge_leads.purge(maintenance, apply=True)
    assert again.processed == 0 and again.deleted == 0
    # a_old ka 'anonymized' event ek hi baar likha gaya.
    assert (
        scalar(
            superuser,
            "SELECT count(*) FROM lead_events WHERE lead_id = :i AND "
            "event_type = 'anonymized'",
            i=a_old,
        )
        == 1
    )


def test_lead_dry_run_counts_only(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        old = lead(conn, a, 500)
        anonymized_lead(conn, a, 500)
    run = purge_leads.purge(maintenance, apply=False)
    assert run.examined == 2  # 1 purani lead + 1 purana event (anonymized lead ka)
    assert scalar(superuser, "SELECT status FROM leads WHERE id = :i", i=old) == "new"


def test_failed_anonymization_is_all_or_nothing(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        old = lead(conn, a, 500)
    # Event insert fail (galat type) => lead update bhi wapas.
    monkeypatch.setattr(
        purge_leads,
        "ANONYMIZE_BATCH",
        purge_leads.ANONYMIZE_BATCH.replace("'anonymized', '{}'", "'bogus', '{}'"),
    )
    run = purge_leads.purge(maintenance, apply=True)
    assert run.failed_tenants[0].error is not None
    assert scalar(superuser, "SELECT status FROM leads WHERE id = :i", i=old) == "new"
    assert (
        scalar(
            superuser,
            "SELECT email_ciphertext IS NOT NULL FROM leads WHERE id = :i",
            i=old,
        )
        is True
    )
    monkeypatch.undo()
    assert purge_leads.purge(maintenance, apply=True).processed == 1


def test_concurrent_lead_workers_anonymize_each_lead_once(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        for _ in range(20):
            lead(conn, a, 500, events=0)
    results: list[Any] = []

    def worker() -> None:
        results.append(purge_leads.purge(maintenance, apply=True, batch=3))

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.processed for r in results) == 20
    assert sum(r.failed for r in results) == 0
    assert count(superuser, "lead_events", a, "event_type = 'anonymized'") == 20


# --- idempotency keys ---


def test_only_expired_idempotency_keys_go_and_tenants_are_isolated(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    with superuser.begin() as conn:
        ca = conversation(conn, a, 1, messages=0)
        cb = conversation(conn, b, 1, messages=0)
        idem(conn, a, ca, expired=True, n=4)
        idem(conn, a, ca, expired=False, n=2)
        idem(conn, b, cb, expired=True, n=3)
    result = TenantResult(a)
    purge_idempotency._purge_tenant(maintenance, result, Params(True, 3, 100, "r"))
    assert result.deleted == 4
    assert count(superuser, "idempotency_keys", a) == 2  # pending kaam bacha
    assert count(superuser, "idempotency_keys", b) == 3  # b ko chhua nahi
    run = purge_idempotency.purge(maintenance, apply=True)
    assert run.deleted == 3
    assert count(superuser, "idempotency_keys", a) == 2
    assert sum(r["count"] for r in audit(superuser, a, "idempotency_keys.purge")) == 4


def test_idempotency_batches_are_bounded(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conv = conversation(conn, a, 1, messages=0)
        idem(conn, a, conv, expired=True, n=10)
    first = purge_idempotency.purge(maintenance, apply=True, batch=3, max_per_tenant=4)
    assert first.deleted == 4
    assert purge_idempotency.purge(maintenance, apply=True, batch=3).deleted == 6
    assert purge_idempotency.purge(maintenance, apply=False).examined == 0


def test_concurrent_idempotency_workers_delete_each_key_once(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conv = conversation(conn, a, 1, messages=0)
        idem(conn, a, conv, expired=True, n=30)
    results: list[Any] = []

    def worker() -> None:
        results.append(purge_idempotency.purge(maintenance, apply=True, batch=4))

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.deleted for r in results) == 30
    assert count(superuser, "idempotency_keys", a) == 0


# --- common behaviour and security ---


def test_bad_limits_are_refused(maintenance: Engine) -> None:
    with pytest.raises(RetentionError, match="batch"):
        retention.run_job(maintenance, "x", lambda *_: None, apply=False, batch=0)
    with pytest.raises(RetentionError, match="max_per_tenant"):
        retention.run_job(
            maintenance, "x", lambda *_: None, apply=False, max_per_tenant=0
        )


def test_stop_request_ends_a_run_between_units(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        for _ in range(3):
            conversation(conn, a, 300, messages=1)
    calls = {"n": 0}

    def stop_after_first_unit() -> bool:
        calls["n"] += 1
        return calls["n"] > 3  # tenant loop (a, b) ke baad pehli unit ke andar

    run = purge_conversations.purge(
        maintenance, apply=True, should_stop=stop_after_first_unit
    )
    assert run.processed < 3
    assert (
        purge_conversations.purge(maintenance, apply=True).processed
        == 3 - run.processed
    )


def test_run_stops_before_next_tenant(
    maintenance: Engine, tenants: tuple[UUID, UUID]
) -> None:
    run = purge_idempotency.purge(maintenance, apply=False, should_stop=lambda: True)
    assert run.stopped and run.tenants == []


def test_logs_and_audit_never_contain_personal_data(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
    caplog: pytest.LogCaptureFixture,
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        lead(conn, a, 500)
        conversation(conn, a, 300)
    with caplog.at_level(logging.DEBUG):
        for job in (purge_conversations, purge_leads, purge_idempotency):
            retention.log_job(job.purge(maintenance, apply=True), "done")
    text_logged = " ".join(
        f"{r.getMessage()} {getattr(r, 'tenant_id', '')}" for r in caplog.records
    )
    assert "SIGNAL" not in text_logged and "5349474e" not in text_logged
    with superuser.connect() as conn:
        details = conn.execute(
            text("SELECT detail::text FROM audit_events WHERE tenant_id = :t"),
            {"t": a},
        ).scalars()
        assert not any("5349474e" in d or "SIGNAL" in d for d in details)


def test_ordinary_runtime_role_cannot_run_any_retention_step(
    runtime: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conv = conversation(conn, a, 300)
        lid = lead(conn, a, 500)
    for sql in (
        "UPDATE conversations SET status = 'purged', purged_at = now() WHERE id = :c",
        "DELETE FROM messages WHERE conversation_id = :c",
        "DELETE FROM idempotency_keys WHERE tenant_id = :t",
        "DELETE FROM lead_events WHERE lead_id = :l",
    ):
        with Session(runtime) as session:
            set_tenant(session, a)
            session.execute(
                text("SELECT set_config('app.conversation_purge', 'on', true)")
            )
            with pytest.raises(ProgrammingError):
                session.execute(text(sql), {"c": conv, "l": lid, "t": a})
    assert not purged(superuser, conv)


def test_maintenance_cannot_read_pii_or_consent(maintenance: Engine) -> None:
    for sql in (
        "SELECT email_ciphertext FROM leads",
        "SELECT content_ciphertext FROM messages",
        "SELECT evidence_ciphertext FROM consent_records",
        "DELETE FROM consent_records",
    ):
        with maintenance.connect() as conn, pytest.raises(ProgrammingError):
            conn.execute(text(sql))


MODULES = (purge_conversations, purge_leads, purge_idempotency)


@pytest.mark.parametrize("module", MODULES)
def test_main_dry_run_then_apply_reports_counts_without_secrets(
    module: Any,
    tenants: tuple[UUID, UUID],
    superuser: Engine,
    capsys: pytest.CaptureFixture[str],
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conversation(conn, a, 300)
        lead(conn, a, 500)
        idem(conn, a, conversation(conn, a, 1, messages=0), expired=True)
    assert module.main([]) == 0
    assert "dry run, nothing" in capsys.readouterr().out
    assert module.main(["--apply", "--batch", "5", "--max-per-tenant", "50"]) == 0
    out = capsys.readouterr().out
    assert "dry run" not in out
    assert os.environ["APP_MAINTENANCE_PASSWORD"] not in out


@pytest.mark.parametrize("module", MODULES)
def test_main_without_a_password_exits_2(
    module: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(_settings: object) -> None:
        raise ValueError("APP_MAINTENANCE_PASSWORD is not set")

    monkeypatch.setattr(module, "build_maintenance_database_url", refuse)
    assert module.main([]) == 2
    assert "APP_MAINTENANCE_PASSWORD" in capsys.readouterr().err


@pytest.mark.parametrize("module", MODULES)
def test_main_exits_1_when_the_database_is_unreachable(
    module: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dead = "postgresql+psycopg://app_maintenance:x@127.0.0.1:1/none"
    monkeypatch.setattr(module, "build_maintenance_database_url", lambda _s: dead)
    assert module.main([]) == 1
    assert "cannot list tenants" in capsys.readouterr().err


@pytest.mark.parametrize("module", MODULES)
def test_main_exits_1_when_a_tenant_fails(
    module: Any,
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise ProgrammingError("x", {}, Exception("y"))

    monkeypatch.setattr(module, "_purge_tenant", broken)
    # run_job holds a reference made at call time through the module function.
    assert module.main(["--apply"]) == 1
    assert "failures" in capsys.readouterr().err


# --- R6 hardening: lease / atomic audit / lifecycle / qualification_data ---

LEASE_SECONDS = 120.0


def runtime_claim(engine: Engine, tenant: UUID, conv: UUID) -> object:
    """Asli `claim_lease` (brain/repository.py), app_runtime role, apni tx me commit."""
    from uuid import uuid4

    from app.brain.repository import claim_lease

    with Session(engine) as session:
        set_tenant(session, tenant)
        row = claim_lease(session, tenant, conv, uuid4(), LEASE_SECONDS)
        session.commit()
        return row


def last_activity_age_days(engine: Engine, conv: UUID) -> float:
    return float(
        scalar(
            engine,
            "SELECT extract(epoch FROM now() - last_activity_at) / 86400 "
            "FROM conversations WHERE id = :i",
            i=conv,
        )
    )


def test_claimed_turn_lease_takes_conversation_out_of_purge_scope(
    maintenance: Engine,
    runtime: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
) -> None:
    """Asli bachav: claim_lease last_activity_at = now() likhta hai (turn ke dauran)."""
    a, _ = tenants
    with superuser.begin() as conn:
        old = conversation(conn, a, 300)
    assert runtime_claim(runtime, a, old) is not None
    assert last_activity_age_days(superuser, old) < 0.01
    run = purge_conversations.purge(maintenance, apply=True)
    assert (run.examined, run.processed) == (0, 0)
    assert not purged(superuser, old)
    assert count(superuser, "messages", a, f"conversation_id = '{old}'") == 2
    # Turn khatam, phir bhi >= 1 din tak (retention CHECK > 0) purge nahi hoga.
    assert scalar(
        superuser,
        "SELECT turn_lease_id IS NOT NULL FROM conversations WHERE id = :i",
        i=old,
    )


def test_purge_skips_row_locked_by_a_turn_commit_step(
    maintenance: Engine,
    runtime: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
) -> None:
    """Turn ka commit step (lock_owned_lease, FOR UPDATE) row pakde to purge skip."""
    a, _ = tenants
    with superuser.begin() as conn:
        old = conversation(conn, a, 300)
    cutoff = scalar(superuser, "SELECT now() - interval '180 days'")
    with Session(runtime) as turn:
        set_tenant(turn, a)
        turn.execute(
            text(
                "SELECT id FROM conversations WHERE tenant_id = :t AND id = :c "
                "FOR UPDATE"
            ),
            {"t": a, "c": old},
        )
        outcome = purge_conversations._purge_one(
            maintenance, a, old, cutoff, Params(True, 100, 100, "r"), 180
        )
        turn.rollback()
    assert outcome is None
    assert not purged(superuser, old)
    assert count(superuser, "messages", a, f"conversation_id = '{old}'") == 2
    assert audit_rows(superuser, a, "conversations.purge") == []


def waiting_backends(engine: Engine) -> int:
    return int(
        scalar(
            engine,
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
            "AND datname = current_database()",
        )
    )


def test_turn_arriving_while_purge_holds_the_row_cannot_use_purged_conversation(
    maintenance: Engine,
    runtime: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Purge row pakde ho, tab turn aaye: claim_lease ruk kar 0 rows paye."""
    a, _ = tenants
    with superuser.begin() as conn:
        old = conversation(conn, a, 300)
    cutoff = scalar(superuser, "SELECT now() - interval '180 days'")
    in_purge = threading.Event()
    release = threading.Event()
    real_audit = purge_conversations.audit_unit

    def paused_audit(*args: Any, **kwargs: Any) -> None:
        real_audit(*args, **kwargs)
        in_purge.set()  # delete + stub update ho chuke, row lock abhi bhi hai
        assert release.wait(20)

    monkeypatch.setattr(purge_conversations, "audit_unit", paused_audit)
    results: dict[str, object] = {}

    def do_purge() -> None:
        results["purge"] = purge_conversations._purge_one(
            maintenance, a, old, cutoff, Params(True, 100, 100, "r"), 180
        )

    def do_turn() -> None:
        results["turn"] = runtime_claim(runtime, a, old)

    purger = threading.Thread(target=do_purge)
    purger.start()
    assert in_purge.wait(20)
    claimer = threading.Thread(target=do_turn)
    claimer.start()
    for _ in range(100):  # turn sach me row lock par ruka hai
        if waiting_backends(superuser) >= 1:
            break
        threading.Event().wait(0.1)
    assert waiting_backends(superuser) >= 1
    assert "turn" not in results
    release.set()
    purger.join(20)
    claimer.join(20)
    assert results["purge"] is not None
    assert results["turn"] is None  # purged conversation par naya turn nahi
    assert purged(superuser, old)


def test_purge_cannot_delete_while_lease_conversation_is_fresh_even_if_lease_stale(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    """Lease wali conversation bhi sirf last_activity_at se judge hoti hai."""
    a, _ = tenants
    with superuser.begin() as conn:
        fresh = conversation(conn, a, 0.01, lease=True)
    run = purge_conversations.purge(maintenance, apply=True)
    assert run.examined == 0
    assert not purged(superuser, fresh)


def test_maintenance_role_cannot_read_lease_columns(maintenance: Engine) -> None:
    """Lease check ke liye naya grant nahi: role lease columns padh hi nahi sakta."""
    with (
        pytest.raises(ProgrammingError, match="permission denied"),
        maintenance.connect() as conn,
    ):
        conn.execute(text("SELECT turn_lease_until FROM conversations"))


@pytest.mark.parametrize("status", ["active", "closed", "handed_off"])
def test_every_non_purged_status_follows_the_same_retention_rule(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID], status: str
) -> None:
    """Approved F-13 rule pinned: status se nahi, sirf last_activity_at se faisla."""
    a, _ = tenants
    with superuser.begin() as conn:
        idle = conversation(conn, a, 300, status=status)
        recent = conversation(conn, a, 5, status=status)
    purge_conversations.purge(maintenance, apply=True)
    assert purged(superuser, idle)
    assert not purged(superuser, recent)


def test_audit_insert_failure_rolls_the_conversation_purge_back(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import OperationalError

    a, _ = tenants
    with superuser.begin() as conn:
        old = conversation(conn, a, 300)

    def boom(*_a: Any, **_k: Any) -> None:
        raise OperationalError("audit", {}, Exception("insert failed"))

    monkeypatch.setattr(purge_conversations, "audit_unit", boom)
    run = purge_conversations.purge(maintenance, apply=True)
    assert (run.processed, run.failed) == (0, 1)
    assert not purged(superuser, old)
    assert count(superuser, "messages", a, f"conversation_id = '{old}'") == 2
    monkeypatch.undo()
    assert purge_conversations.purge(maintenance, apply=True).processed == 1
    rows = [
        r
        for r in audit_rows(superuser, a, "conversations.purge")
        if r["outcome"] == "success"
    ]
    assert len(rows) == 1  # retry ne ek hi success record likha


def test_audit_insert_failure_rolls_the_lead_anonymization_back(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import OperationalError

    a, _ = tenants
    with superuser.begin() as conn:
        old = lead(conn, a, 400)

    def boom(*_a: Any, **_k: Any) -> None:
        raise OperationalError("audit", {}, Exception("insert failed"))

    monkeypatch.setattr(purge_leads, "audit_unit", boom)
    failed = purge_leads.purge(maintenance, apply=True)
    assert failed.failed >= 1
    assert count(superuser, "leads", a, f"id = '{old}' AND status = 'new'") == 1
    assert count(superuser, "lead_events", a, f"lead_id = '{old}'") == 1
    monkeypatch.undo()
    purge_leads.purge(maintenance, apply=True)
    purge_leads.purge(maintenance, apply=True)
    assert sum(r["count"] for r in audit(superuser, a, "leads.anonymize")) == 1


def test_idempotency_audit_failure_rolls_the_delete_back(
    maintenance: Engine,
    superuser: Engine,
    tenants: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import OperationalError

    a, _ = tenants
    with superuser.begin() as conn:
        ca = conversation(conn, a, 1, messages=0)
        idem(conn, a, ca, expired=True, n=2)

    def boom(*_a: Any, **_k: Any) -> None:
        raise OperationalError("audit", {}, Exception("insert failed"))

    monkeypatch.setattr(purge_idempotency, "audit_unit", boom)
    purge_idempotency.purge(maintenance, apply=True)
    assert count(superuser, "idempotency_keys", a) == 2


def test_dry_run_writes_no_audit_rows_for_any_job(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    a, _ = tenants
    with superuser.begin() as conn:
        conversation(conn, a, 300)
        lead(conn, a, 400)
    purge_conversations.purge(maintenance, apply=False)
    purge_leads.purge(maintenance, apply=False)
    purge_idempotency.purge(maintenance, apply=False)
    assert (
        scalar(
            superuser,
            "SELECT count(*) FROM audit_events WHERE tenant_id = :t "
            "AND action IN ('conversations.purge', 'leads.anonymize', "
            "'lead_events.purge', 'idempotency_keys.purge')",
            t=a,
        )
        == 0
    )


def test_lead_qualification_data_defaults_empty_and_is_not_touched(
    maintenance: Engine, superuser: Engine, tenants: tuple[UUID, UUID]
) -> None:
    """App code qualification_data nahi likhta; anonymize usko nahi chhoota."""
    a, _ = tenants
    with superuser.begin() as conn:
        old = lead(conn, a, 400)
    before = scalar(
        superuser, "SELECT qualification_data::text FROM leads WHERE id = :i", i=old
    )
    assert before == "{}"
    purge_leads.purge(maintenance, apply=True)
    after = scalar(
        superuser, "SELECT qualification_data::text FROM leads WHERE id = :i", i=old
    )
    assert after == "{}"
    assert count(superuser, "consent_records", a) >= 1  # consent evidence rehta hai


def test_nothing_in_app_code_writes_qualification_data() -> None:
    """Tripwire: koi writer aaye to pehle anonymization + grant ka faisla zaroori."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    offenders = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if "qualification_data" in p.read_text(encoding="utf-8")
    ]
    assert offenders == [], (
        "qualification_data is a free jsonb that app_maintenance cannot clear; "
        "see docs/RETENTION.md before writing personal data into it"
    )
