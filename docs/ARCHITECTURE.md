# Architecture, trust boundaries and data flows

This document describes the target system. Each part is marked **built** or **not built** as of migration 0013. Table details are in `DATABASE_DESIGN.md`.

## Style

A modular monolith: one codebase, one PostgreSQL and three processes (API, voice, worker). No Kubernetes, Kafka, MongoDB, Jenkins or microservices without a measured need.

```
 Customer website                     Business staff
   Widget (React)                       Admin dashboard (React)
      | HTTPS / WebSocket / WebRTC         | HTTPS, OIDC login (Keycloak)
======|====================================|============ boundary 1: internet
      v                                    v
   Nginx --------------------------------------
      |                    |
      v                    v
   API process          Voice process (Pipecat)
      |____ shared modules: auth, conversations, brain, tools, leads ____|
      |                    |                         |
      |                    |                    Worker process (Celery)
======|====================|=========================|== boundary 2: data
      v                    v                         v
   PostgreSQL with RLS                     Redis: cache, limits, queue
======================================================== boundary 3: vendors
   LLM, STT, TTS, embeddings, calendar: only through adapters
```

Built today: the API process (health and tenants endpoints), PostgreSQL with RLS, and Redis for rate limiting only.

## Trust boundaries

| Boundary | Not trusted | Check | Owner module | State |
|---|---|---|---|---|
| Customer browser to API | Tenant ID, message text, origin | Signed widget session, verified domain, rate limit | `app/auth`, `app/cache` | Not built |
| Staff to API | Token contents | JWT signature and claims, then membership in PostgreSQL | `app/auth` | Built. The platform endpoints under `/tenants` still use a temporary admin token (`app/api/admin_auth.py`) |
| API to PostgreSQL | Mistakes in application code | `app_runtime` role and forced RLS | `app/database`, migrations | Built |
| API to platform-wide data | The API process itself | A separate database role | `app/database`, migrations | Built for tenants: only `app_platform` can list or create them. The API process holds both passwords, so a fully compromised process still has access |
| Maintenance job to database | A purge that deletes too much | `app_maintenance` may delete only through the audit trigger: own role, per-transaction flag, row older than the tenant's retention and 365 days; deletes and their record are one transaction | `app/database/purge_audit.py`, migration 0014 | Built |
| Migration step to database | Long-lived owner credentials in the API, superuser rights in routine migrations | One-off `migrate` service as `app_owner`, which is not a superuser | `app/database/migrate.py`, `compose.yaml` | Built |
| Schema owner to superuser | Code that `app_owner` stored in the database (triggers, functions) | The superuser never writes to application tables after 0012; Alembic as superuser needs an exact fingerprint match | `app/database/migration_guard.py`, `fingerprint.py` | Built |
| Model to tools | Every model output | Schema, permission, business rule, idempotency | `app/tools` | Not built |
| Documents to prompt | Text inside documents | Treated as data, never as instructions | `app/ai` | Not built |
| System to vendors | Availability and data handling | Timeout, fallback, send only the needed data | `app/ai` adapters, `app/voice` | Not built |

## Identity and authorization (decision D-07, 2026-12-29)

- One Keycloak realm for all tenants.
- Staff sign in with email and password.
- Tenant owners and administrators must also use TOTP multi-factor authentication.
- Keycloak says who the user is. PostgreSQL memberships, roles and permissions say what the user may do in which tenant.
- A user is identified by the pair (issuer, subject).

State: the identity tables are built (migration 0007). Keycloak runs in local Compose (`auth` profile) with an importable realm. The API validates access tokens (`app/auth/`). `require_permission` (`app/auth/authorization.py`) then checks the user, membership, role and permission in PostgreSQL on every request.

- The API's database role can read common system roles (null tenant) and their permissions, but cannot change them. It has no write grants on the identity tables, and the policies refuse such writes even if a grant is added later.
- It can read only `id`, `issuer` and `subject` from `users`, not the email columns. `users` is global and has no RLS.

Open security items:

- MFA is not checked by the API. Access tokens carried no usable MFA claim in tests, so this needs its own decision.
- An issued token stays valid until it expires (300 seconds), even after logout or after the account is disabled in Keycloak. Tenant access can be cut at once by suspending the membership. `GET /auth/me` reads no database and still answers until expiry. There is no platform-wide disabled flag on `users`.
- `app_owner` can still tamper with audit data through schema changes: it can disable triggers, lift forced RLS or truncate tables, and it could replace the purge trigger. Accepted by the owner on 2026-12-29. Only a copy of the audit log outside this database would solve it.
- `X-Admin-Token` is still in use. Removing it is a separate item and needs a Keycloak platform-admin login first.
- Authenticated 403 denials are stored in `security_events`. 401 failures are only logged. After 20 denials in a minute a user gets 429 and no more rows are stored.

## Business data (P3-1, decision: owner, 2026-12-29)

Prices, stock and hours are structured data in PostgreSQL (DATABASE_DESIGN.md sections 4 and 30), queried with SQL and never retrieved through RAG. Migration 0015 adds the five tables with forced RLS, composite tenant-aware foreign keys and an exclusion constraint against overlapping prices; `app_runtime` can read, insert and update listed columns, never delete.

The endpoints (`app/api/business_profile.py`, `business_hours.py`, `products.py`, `services.py`, `prices.py`, `catalog.py`) sit on the existing `require_permission` path, so every call needs a token, an active membership and the permission; the session they use already carries the tenant, so RLS applies to every statement. Writes and their audit rows share one transaction.

The read model is `app/business/queries.py`: `effective_price`, `is_open_now`, `catalog` and `business_hours`. The API uses it today and the LangGraph tools will use the same functions, so the agent reads the same authoritative rows under the same tenant context. It holds SELECT statements only.

- The model never supplies a price, a stock level or an opening time: those come from these queries. When a row is missing the result says so (`price: null`, `reason: "profile_missing"`), so an answer can say "I don't have that" instead of inventing it.
- Product and service text is tenant-written data. It is carried through as data and never read as instructions, in line with the prompt-injection rule above.
- Opening hours are judged in the tenant's own IANA zone, so summer time needs no special case. Overnight hours and split shifts are not possible yet (one window per weekday, migration 0015).

## Rate limiting (decision: owner, 2026-12-29)

`app/cache/rate_limit.py` counts in Redis with one Lua script, so a count is atomic across workers. Limits are listed in the README.

- Redis down: platform admin endpoints close (503), user endpoints continue without limits. After a failure the API waits 2 seconds before it asks Redis again, so a hanging Redis does not hold every request.
- The client address comes from the connection. Uvicorn replaces it with `X-Forwarded-For` only when the connection comes from `FORWARDED_ALLOW_IPS` (Compose: `TRUSTED_PROXY_IPS`), which is empty by default. Uvicorn's own default trusts localhost.
- IPv6 clients are counted per /64 network.

Known limits:

- The window is fixed, so up to twice the limit can pass around the change of a minute.
- While Redis is down, user endpoints have no limits, and denials are stored without a cap.
- Someone who shares an IP with an attacker can be kept off the admin endpoints.
- On Docker Desktop, clients can appear with one gateway address and then share the IP limits.
- The hashes are not anonymous: anyone who can read Redis can test a guessed IP address or user ID.
- Redis has no password or TLS. It is reachable only inside the Compose network. Production needs both.

## Data flows (none of these is built)

**Chat turn:** verify the session, set the tenant, store the customer message, run the sales brain, query SQL for facts or RAG for documents, check the evidence, answer with citations or abstain, store the answer.

**Voice turn:** audio, speech detection, STT, the same brain with the same conversation ID, TTS. No database connection is held while waiting for a vendor. After an interruption only the spoken part is stored.

**Document ingestion:** upload, validate, parse, chunk, embed, verify, then activate in one transaction. Only the active version can be searched.

**Lead capture:** the customer confirms, the backend writes the consent row, inserts the lead in the same transaction with a foreign key to that consent, and writes an outbox event. The worker publishes it.

## Threats

| Threat | Control | State |
|---|---|---|
| One tenant reads another tenant's data | Forced RLS, composite tenant-aware keys, isolation tests | Built for existing tables |
| Compromised API changes the schema | The API has no owner credentials | Built |
| SQL injection in a normal endpoint acts as platform admin | Separate database role `app_platform` | Built |
| Fully compromised API process acts as platform admin | A separate admin service | Not built |
| Secrets appear in logs | Redaction, no query strings in access logs | Built |
| Audit history is altered | Append-only table with triggers; expired rows leave only through the audited purge (365-day floor) | Built |
| Login guessing and request floods | Rate limiting per IP and per user | Built. The API does not check MFA. Large floods need a control in front of the API |
| Instructions hidden in documents or chat | Model proposes, backend authorizes | Not built |

## Rules that do not change

1. Prices, stock, hours, leads and appointments come from SQL, never from RAG.
2. The model proposes and the backend authorizes.
3. A client-supplied tenant ID is only a request until a membership or session proves it.
4. Every tenant table has `tenant_id`, forced RLS and tenant-aware foreign keys.
5. No lead without recorded consent.
6. "Search failed" and "nothing found" are different answers.
7. Business code never imports a vendor SDK.
8. Migrations are the only way to change the schema.

## Capacity

200 or more concurrent sessions is a target. It has not been measured. No load test exists.

## P4 Sales Brain schema and encryption (migration 0016, R3)

The P4 data model and the field-encryption foundation are built (R3); the Sales Brain runtime, the conversation/lead APIs and the retention jobs are later milestones. PostgreSQL stays authoritative: eight tenant-scoped tables (conversations, messages, summaries, consent, idempotency keys, leads, lead events, handoff events) hold the data, with forced RLS, append-only history behind maintenance-only purge doors, a database-enforced consent→lead relationship, and write-once encrypted lead PII. Sensitive fields are encrypted with AES-256-GCM (`app/crypto`) using keys kept outside the database and the repository; the LLM, when it is added, will never see keys or ciphertext. See `docs/DATABASE_DESIGN.md` section 31 and `docs/DEVOPS.md` for the key lifecycle.
