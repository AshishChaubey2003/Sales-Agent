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
- A conversation is one transaction: row lock (`FOR UPDATE SKIP LOCKED`), cutoff re-checked under the lock, child deletes, stub update. A turn in progress holds the row lock, so the conversation is skipped and picked up on a later run. `app_maintenance` cannot read `turn_lease_*`; protection comes from the row lock and from `last_activity_at`, which a turn sets to `now()` when it takes the lease.
- Leads are anonymized in batches with `FOR UPDATE SKIP LOCKED`; the lead update and its event are one statement.
- Limits per transaction: `lock_timeout` 5 s, `statement_timeout` 60 s, batch size configurable (default 1000), per-tenant cap per run (default 5000) so one tenant cannot hold a run.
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

1. An `active` conversation with no activity for the whole retention window (at least one day, default 180) is treated as abandoned and purged, as the approved design says. Say so if such conversations should be closed first.
2. `qualification_data` on a lead is not changed by anonymization: `app_maintenance` has no grant on it, and 0016 may not be edited. It must not hold personal data.
3. Audit rows for multi-transaction jobs are written after the work, in their own transaction. A crash between the two leaves finished work without its summary row.
4. Consent retention, `security_events` retention and the outbox and webhook jobs need decisions or tables that do not exist yet.
5. The Compose service and healthcheck were not run on Docker in the build sandbox.
