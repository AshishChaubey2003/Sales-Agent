# Data retention (R6)

Scope: what is removed or anonymized, when, by what, and what is guaranteed. Source of
the periods: the approved design (`DATABASE_DESIGN.md` sections 14 and 29, decisions
D9, S-4, S-5) and the owner's 2026-12-22 retention decisions. No period here was invented.

## Policy

| Data | Rule | Job |
|---|---|---|
| `messages`, `conversation_summaries`, `handoff_events` | Deleted when the conversation's `last_activity_at` is older than `tenant_settings.retention_messages_days` (default 180, read per tenant at run time). The comparison is strict (`<`). `expires_at` is informational only | `purge_conversations` |
| `conversations` | Row stays, `status = 'purged'`, `purged_at` set, turn lease cleared. `leads` and `consent_records` reference it, and the stub holds no content | `purge_conversations` |
| `leads` | 365 days after `created_at`: name, email, phone ciphertext, both blind indexes, `key_id`, `blind_index_key_id` set to NULL, `status = 'anonymized'`, `anonymized_at` set. An `anonymized` lead event (actor `maintenance`) is written in the same statement | `purge_leads` |
| `lead_events` | Deleted 365 days after the lead's `anonymized_at` | `purge_leads` |
| `idempotency_keys` | Deleted when `expires_at < now()` (24 hours) | `purge_idempotency` |
| `consent_records` | Never deleted or changed. Legal review of wording and retention is deferred | none |
| `audit_events` | Existing `purge_audit`, 365-day floor. The worker runs it only when `MAINTENANCE_AUDIT_PURGE_ENABLED=true` | `purge_audit` |
| `outbox_events` (7 days), `webhook_events` (30 days) | Policy approved, but the tables do not exist in the repository yet, so there is nothing to clean. Add a job in the PR that creates them | not implemented |
| `security_events` | No approved period; untouched | not implemented |

365 days means a fixed `interval '365 days'` on `timestamptz`, so neither the session time
zone nor a leap year moves the cutoff.

## How it is kept safe

- Role: `app_maintenance` only. It cannot read message, lead PII or consent columns, and cannot update or delete consent rows. The runtime role cannot run any step.
- Each statement runs after `set_tenant`, so RLS applies. No unscoped DELETE exists; the triggers from migration 0016 are the real doors (`app.conversation_purge` plus a cutoff, `app.lead_purge`, expired-only idempotency delete) and fail closed.
- A conversation is one transaction: row lock (`FOR UPDATE SKIP LOCKED`), cutoff re-checked under the lock, child deletes, stub update. A turn does **not** hold a database lock while it runs: its lease is a committed column and the model call happens outside any transaction. The protection is therefore this chain, each link covered by a concurrency test:
  1. `claim_lease` sets `last_activity_at = now()` in the same UPDATE that takes the lease, and the retention window is at least one day (CHECK > 0 days) while a lease lasts minutes, so a conversation with a live turn is never a purge candidate.
  2. If a turn starts after the candidate list was read, the cutoff is checked again under `FOR UPDATE SKIP LOCKED` and the conversation is skipped.
  3. If the turn's own short commit step holds the row, the purge skips it; if the purge holds the row, the turn's `claim_lease` waits, then finds `status = 'purged'` and gets no lease (409).
  `app_maintenance` cannot read `turn_lease_*` (no grant, tested), so it never judges a lease directly. No new grant was added.
- Leads are anonymized in batches with `FOR UPDATE SKIP LOCKED`; the lead update and its event are one statement.
- Limits per transaction: `lock_timeout` 5 s, `statement_timeout` 60 s, batch size configurable (default 1000), per-tenant cap per run (default 5000) so one tenant cannot hold a run.
- Each audit row is written in the same transaction as the work it describes (one row per purged conversation with per-table counts; one per anonymized or deleted batch). The work and its record commit together or not at all, and a retry cannot add a second record for work that already committed. If the audit insert fails, the work rolls back.
- A failed unit is rolled back and counted; the run continues with the next unit and tenant. Only the error type name is logged. Logs, audit details and the status file contain counts, ids and timestamps, never personal data.
- Re-running is safe: finished work no longer qualifies. A worker killed mid-run leaves nothing half done.

## Worker

`python -m app.database.maintenance_worker once|loop|health|status` (`--apply` to change data).
Each job takes a PostgreSQL advisory lock (`pg_try_advisory_lock`); a second worker skips it,
and a dead process releases it with its connection. Status is a small JSON file
(`MAINTENANCE_STATUS_FILE`) with, per job: last start, finish and success time, outcome,
duration, examined / processed / deleted / skipped / failed, consecutive failures. `health`
fails when the last cycle is older than three intervals or a job failed three cycles in a row.

Settings: `MAINTENANCE_INTERVAL_SECONDS` (60-86400, default 3600), `MAINTENANCE_BATCH_SIZE`,
`MAINTENANCE_MAX_PER_TENANT`, `MAINTENANCE_AUDIT_PURGE_ENABLED`, `MAINTENANCE_STATUS_FILE`.

## Open points for the owner

1. **Active conversations.** The approved design (F-13, section M) purges by `last_activity_at` and tenant retention, whatever the status; nothing in the code closes idle conversations, so an `active` conversation idle for the whole window (at least one day, default 180) is purged. This is pinned by a test for `active`, `closed` and `handed_off`. A live turn is protected (see above). The policy was not changed. Options: keep it; or add an idle-close step first and purge only closed ones (new behaviour, needs approval).
2. **`qualification_data`.** No application code reads or writes it today (a test fails if any is added), so it holds `{}`. It is a free jsonb and `app_maintenance` has no grant on it, so anonymization would not clear it. Smallest safe change if you want it covered now: an additive migration granting `UPDATE (qualification_data)` to `app_maintenance` and resetting it to `{}` in the anonymization statement (the exact-rights tests and `check_migrations.sh` would be updated). Not done, because nothing writes it. Until then it must not hold personal data. Consent evidence is untouched by anonymization.
3. Consent retention, `security_events` retention and the outbox and webhook jobs need decisions or tables that do not exist yet.
4. The Compose service and healthcheck were checked with `docker compose config` and a real subprocess (SIGTERM, health, advisory locks), but not run on a Docker daemon in the build sandbox.
