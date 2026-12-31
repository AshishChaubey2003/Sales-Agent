# Changelog

All notable changes to this project are recorded here.

## [Unreleased]

### Fixed (pre-deployment hardening)
- `scripts/prod/deploy.sh` could skip the pre-migration backup if the "does the database hold data?" query failed transiently (`… || echo 0` treated an error as an empty database). The decision now lives in `pre_migration_backup` (`scripts/prod/lib.sh`) and is fail-closed: it backs up when data is confirmed, allows the first-install path only when absence is confirmed, and stops the deployment on any error, empty or unexpected answer, or backup failure — so migrations never run without a required backup. The check uses two queries — first `to_regclass` to confirm the `tenants` table exists, then `exists` to read it — because a single statement that reads from `tenants` fails to parse on a brand-new database (the relation is resolved at plan time, before `CASE` short-circuits). New `scripts/prod/test_deploy_backup.sh` covers every case (run in CI); the real-database first-install path is exercised by the production-stack integration test.

### Added (Cloudflare Tunnel as the public ingress)
- `cloudflared` service in `compose.prod.yaml` (profile `tunnel`, started by `deploy.sh` only when `CLOUDFLARE_TUNNEL_TOKEN` is set) dials outbound to Cloudflare; the server publishes nothing on its public interface (`web` now binds 80/443 to `127.0.0.1` only) and Cloudflare routes the public hostname to Caddy over the internal network. `infra/caddy/Caddyfile` now uses `tls internal` (public ACME cannot run with no public port). This makes the unpatched Caddy CVE-2026-97044 TLS/SNI path **unreachable from the internet** (not fixed). New `CLOUDFLARE_TUNNEL_TOKEN` env var (template + `check_env.py` warning); runbook in `docs/deployment/configuration.md`. The CI smoke test asserts the loopback-only bindings.

### Security (reassessed, no code version change)
- Caddy 2.11.9 is the newest release; its bundled Go stdlib/`x/net`/`klauspost-compress` carry HIGH denial-of-service CVEs with no fixed Caddy release yet. Only CVE-2026-97044 (CPU cost of a long TLS SNI) is reachable in this configuration; the rest are not reached or not affected. Documented in `docs/deployment/configuration.md` with compensating controls and the upgrade trigger. `apk upgrade` patches only OS packages, not the Go binary.

### Added (production deployment for one server; nothing is deployed)
- `compose.prod.yaml`: Caddy, API, PostgreSQL, Redis, Keycloak with its own database and the retention worker (still a dry run). Only 80 and 443 are published; five separate networks, memory limits, log rotation, health checks, no root processes. `compose.yaml` is unchanged
- `infra/caddy`: automatic HTTPS and an allow-list of public paths. API documentation, platform admin endpoints, the Keycloak console and the master realm are closed, also in encoded or dotted spellings
- `infra/keycloak`: optimized production image; the production realm is rendered from `realm-export.json`, so there is one source
- `scripts/prod`: secret and key generation, settings check, deploy, encrypted backup, restore (check, drill, apply to an empty server), temporary Keycloak console over SSH
- `python -m app.ops.first_owner`: first company and owner, with MFA
- CI job `production-stack`, tests, and `docs/deployment` (runbook, settings, backup)

### Changed
- Admin dashboard: production builds live under `/admin/`; the development server is unchanged

### Fixed
- `python -m app.crypto.check_keys --verify` reported FAIL for correctly encrypted messages because it used another column label than the app. Stored data was never affected

### Added (P9 PR 82: admin dashboard)
- `frontend/admin-dashboard`: React + TypeScript + Vite dashboard for business staff. Keycloak sign-in (authorization code + PKCE, public client `sales-agent-admin`, tokens in memory only); every call goes to the existing tenant-scoped admin APIs with the user's bearer token, so RBAC and tenant isolation stay enforced by the server
- Sections: Overview (live counts, derived 14-day trend, recent activity), Conversations (list, filter, transcript, handling status, handoff actions), Leads (masked list, confirm-then-reveal, audited), Human handoffs (pending / in progress / history), Widget settings (key, allowed origins, enable/disable, rotate with confirmation, install snippet builder), AI settings (default language), Team & account (retention settings, identity)
- Knowledge base and team/role management are shown as "not available": the backend has no API for them, and nothing is simulated
- Responsive (mobile drawer, stacked tables), WCAG-minded (landmarks, focus, labels; axe clean on all pages), no animation beyond a reduced-motion-safe spinner
- CI job `admin-dashboard` (lint, types, tests, build, `npm audit`, bundle secret scan)
- No backend, migration or schema change

### Added (P8 PR 3: embeddable website widget)
- `frontend/customer-chat/src/widget`: `widget.js` (single IIFE script) renders a floating launcher and chat panel inside a closed Shadow DOM, reusing the shared `ChatPanel`, API client and browser voice from PR 2
- Snippet reads `data-tenant-id`, `data-tenant-key`, optional `data-api-base-url`, title, welcome, accent, position, voice, lang; all validated (https API only, text-only strings, allow-listed colours/positions); initialises once; never throws into the host page
- Session starts only when the visitor first opens the chat; close keeps the conversation; mic and speech stop on close
- `scripts/check-bundle.mjs`, CI builds the widget and fails on server secret names, Groq-key shape or localhost URLs in either bundle; example host page and demo server (`npm run demo`)
- No backend, migration or schema change

### Added (P8 PR 2: customer chat application)
- `frontend/customer-chat`: React + TypeScript + Vite chat for website visitors using only the existing `/public/v1` API (session, conversation, messages, history, handoff, close). No AI or authorization logic in the browser; visitor token kept in memory only
- Browser voice: Web Speech recognition (mic only after a click, editable transcript, never auto-sent) and optional read-aloud (off by default, stop control); text chat works when voice is unsupported
- Handles backend down, expired token, invalid key/origin, rate limit (Retry-After), turn in progress, timeouts, malformed responses; failed sends retry with the same `client_message_id`
- `.github/workflows/frontend-ci.yml` (path filtered): lint, type check, tests, build, `npm audit`, secret-name scan of the bundle
- No backend, migration or schema change

### Added (P8 PR 1: website-widget visitor access and admin console APIs)
- Migration `0017_widget_keys`: one row per tenant (public key, allowed origins, enabled), forced RLS; `app_runtime` gets SELECT/INSERT and column-limited UPDATE only
- `POST /public/v1/sessions` (tenant id + public key + allow-listed `Origin`) returns a short-lived HMAC-signed visitor token (`VISITOR_TOKEN_SECRET`, no new library). The token holds only tenant id, visitor id and expiry; the server grants `sales_brain.chat` + `leads.capture` and nothing else. Every refusal is the same generic 403; per-IP, per-visitor and per-tenant rate limits
- `/public/v1/conversations` create, get (own history), messages, handoff, close; a visitor sees only conversations it created (other visitor gets 404). CORS applies to `/public/v1` only (bearer token, no cookies)
- Admin console (Keycloak + existing permissions, tenant-scoped, audited): conversation detail, masked lead list, audited lead reveal, handoff list/acknowledge/resolve, usage counts, widget key get/rotate/origins/enable
- No Groq key, no platform admin token and no frontend code is involved; no change to existing migrations, encryption or AAD

### Added (P4 R5-E3: internal Sales Brain conversation API)
- `app/auth/actor.py` `load_actor`: permissions of the authenticated user in the path tenant, read from the existing memberships/roles/permissions tables on the RLS session on every request (no token, body or LLM input is trusted); no active membership means 403
- `app/brain/runtime.py` + FastAPI lifespan: keys, Groq provider, tool registry and services are built at startup, never at import; missing `DATA_KEYS_FILE` / `GROQ_API_KEY` / `GROQ_MODEL` leaves the brain unconfigured (stable 503 `brain_not_configured`, rest of the API keeps working); no FakeProvider in production; no LLM or DB call at startup; closed on shutdown
- `app/api/conversations.py`: `POST/GET /tenants/{id}/conversations`, `POST .../{cid}/close`, `POST .../{cid}/messages` (staff only, `sales_brain.chat` / `conversations.read`); strict request models (`extra=forbid`, content 1-4000), fixed error codes (404/403/409/422/503, `Retry-After` on `turn_in_progress`), `Cache-Control: no-store`, listing is metadata only (own conversations, all with `conversations.read_all`)
- Per-user message rate limit (`rate_limit_user_messages`, default 30/min, Redis, existing limiter policy: Redis down lets normal users continue; 429 + `Retry-After`)
- No migration, no schema change, no change to encryption, AAD or keys. No history/message-read endpoint yet

### Security (P4 R5-E2 privacy hardening: PII in LLM history)
- Leak found: `_load_window` only redacted email/phone in older messages, so a customer's name (and any obfuscated email) stayed in every later LLM request
- Primary guarantee (structured, no detection): the customer message that led to a validated `capture_lead` call is replaced in later history by a fixed placeholder. The capture turn's assistant message carries an integer `pii_seq` marker in `messages.meta` (no schema change). This also covers details sent before consent, without permission, or after a lead already exists
- Secondary, heuristic layer (`app/brain/redaction.py`, pure): email and phone patterns (now also `a @ b . com`, `(at)` / `[dot]`, sentence-final dots kept) and names from self-introductions (`my name is`, `I am`, `mera naam ... hai`, `main ... hoon`, `Name <mail>`); a learned name is removed from all older messages, only in its Titlecase or UPPER form
- Not detected (documented): lowercase or Devanagari names, names without an introduction, third-party names, `at` / `dot` written as plain words. The current turn's message still goes to the LLM in full (it needs the details to build the tool call)
- No migration, no schema change, no change to encryption, AAD or keys

### Added (P4 R5-E2: deterministic consent and secure lead capture)
- `app/brain/consent.py`: pure, deterministic consent matcher (no LLM, no DB). Fixed English consent text `lead_capture.v1` with its SHA-256 hash; NFC + casefold; at most 200 chars and 8 tokens; English and Hinglish yes/no phrases; a negative or hedging word wins over a yes; anything unclear is ambiguous, never consent. First ambiguous answer asks once more with the same wording, the second counts as no; the answer is only valid as message `prompt_seq + 1`
- `app/brain/consent_flow.py`: wires the matcher into a turn. The consent turn never calls the LLM; the LLM can suggest `give_consent` / `decline_consent` but cannot grant (such labels are ignored), and `record_consent` is not an LLM-callable tool
- `app/brain/leads.py`: strict name / email / phone validation and normalization, blind indexes and AES-256-GCM through the existing crypto module (per-column AAD with the lead id, one key id per row); tool arguments forbid ids; acknowledgements and replies never echo contact details; earlier customer messages are redacted before the LLM sees them
- `app/brain/effects.py`: pending effects are applied inside the existing Tx C in the order handoff, consent, lead capture. Consent row, lead row, `lead_events(created)` and audit rows commit or roll back together. `leads.capture` is checked in the registry and again when the effect is applied; without it nothing is stored and `lead.capture_denied` is audited. Duplicate capture returns a safe `already_captured`; concurrent duplicates create one lead
- `app/brain/repository.py`: consent prompt/evidence lookup, live-grant lookup, consent / lead / lead-event inserts (tenant-scoped, `ON CONFLICT DO NOTHING` for the lead)
- Consent evidence is encrypted separately (AAD with the consent record id) and stays decryptable after the conversation messages are purged
- No migration, no schema change, no revocation endpoint, no lead read/reveal, no outbox, no retention job (E-3 / R6)

### Added (P4 R5-E1: real read-only business tools)
- `app/brain/tools/handlers.py`: handlers for `search_catalog`, `get_item_details`, `check_availability`, `get_business_hours`, `check_business_open_status`, and `build_read_registry()`; same approved names, `business.read` permission and READ kind as the R5-C catalog
- Tenant comes only from the registry's tenant transaction (forced RLS, statement timeout); arguments forbid extra fields and never carry tenant, conversation or user ids. Items are addressed by `ref` (`product:<sku>` / `service:<name>`), so no internal uuid or price id reaches the model
- Only `active` items; search text is escaped for `ILIKE` and bound as a parameter (query up to 100 chars, 1 to 10 results, default 5); names and descriptions are cut (200 / 400 chars) and every result carries an `untrusted_fields` list and a notice; prices come from the existing effective-price rule (discount, then list, else `null`); services report availability as unknown
- `app/business/queries.py`: new `search_items`, `item_by_ref`, `escape_like`; `catalog()` behaviour unchanged. No migration, no schema change, no API endpoint, no consent or lead code

### Added (P4 R5-D: conversation lifecycle)
- `app/brain/conversations.py`: create / get / close with tenant context on every transaction (forced RLS), owner-or-`conversations.read_all` checks, status transitions only `active` to `closed`/`handed_off`, transcripts decrypted only for `conversations.read_all` (audited), others see redacted rows
- `app/brain/turn.py`: three-phase turn. Tx A claims the conversation lease, replays or takes over by idempotency key (request HMAC checked, max 3 attempts, then a fixed `attempts_exhausted` handoff without calling the LLM) and stores the encrypted customer message; the LLM and tools run with no DB connection held; Tx C re-checks the lease, then writes the assistant message, stage/status, idempotency result and audit row together. A failed turn releases its lease and marks the key `failed`, so a retry resumes without a duplicate customer message
- `app/brain/planning.py`: the LLM only returns a strict JSON plan (intent, reply, up to 4 tool calls); the stage comes from the state-machine table and every tool goes through the registry (stage, permission, 4-call and 2-round limits). LLM errors or two invalid plans become a fixed handoff reply with `llm_unavailable` / `validation_failed`
- Pending consent/lead effects are collected but not applied yet (no real lead handlers, no external tools); logs and audit rows never hold message text
- `request_hmac` accepts an optional `key_id` so stored rows verify with their own key; no migration, no schema change
- Known limitation (tracked for future non-database tools): the registry's tool timeout cannot kill a handler thread. A stuck non-DB handler keeps one of the 8 pool workers until it returns; DB tools are protected by `statement_timeout` (80% of the tool timeout). Such tools need their own client timeouts

### Added (P4 R5-C: tool registry)
- `app/brain/tools`: central `ToolRegistry` with a fixed catalog of eight approved tools (name, permission and kind cannot be changed or extended), pydantic argument models (`extra="forbid"`, never `tenant_id`/`conversation_id`/`user_id`), and typed `ToolResult`/`ToolErrorKind`
- Order of checks per call: budget (4 calls per turn, invalid calls count too), known tool, stage (`record_consent`/`capture_lead` only in `lead_capture`), permission, arguments, run with timeout, output model and size check
- READ tools run in their own short transaction with `set_tenant` and a statement timeout (forced RLS applies); EFFECT tools get no database and only add a de-duplicated pending `Effect` to `TurnState`; `run_round` enforces the 2-round limit
- Logs carry tool name, outcome, error kind, duration and tenant id only; argument errors name fields, never values
- No migration, no real tools yet (catalog queries, consent and lead handlers come in later R5 steps)

### Added (P4 R5-B: LLM provider abstraction)
- `app/brain/llm`: `LlmProvider` protocol, a Groq provider (httpx, OpenAI-compatible, optional `json_schema` output) and a scripted `FakeProvider` for tests; no network in the test suite
- Groq safety: key only in the `Authorization` header, host allow-list `https://api.groq.com`, no proxy env, no redirects, retries (jitter, `Retry-After` capped at 10 s) only for 429/5xx/timeout/network, typed `LlmError` kinds, logs carry no key, prompt or reply
- Settings `LLM_PROVIDER`, `GROQ_API_KEY`, `GROQ_MODEL` (no default model), `GROQ_BASE_URL`, `LLM_TIMEOUT_SECONDS` (20), `LLM_MAX_RETRIES` (2); missing key or model means `not_configured`; the fake provider is refused when `APP_ENV=production`; the Groq key joins the log redaction list
- `httpx` is now a runtime dependency (lock files updated); `compose.brain.yaml` passes `GROQ_API_KEY` and `GROQ_MODEL` through

### Added (migrate `--target`)
- `python -m app.database.migrate --target REVISION` upgrades to a given revision (default `head`, unchanged) with the same ownership and migration-guard checks; a lower target is a no-op, an unknown one fails without changes

### Added (P4 R3: migration 0016 and encryption foundation)
- Migration 0016: eight tenant-scoped P4 tables (`conversations`, `messages`, `conversation_summaries`, `consent_records`, `idempotency_keys`, `leads`, `lead_events`, `handoff_events`) with forced RLS, `tenant_isolation` policies, composite tenant FKs `ON DELETE RESTRICT`, append-only triggers with maintenance-only purge doors, write-once lead PII, and a one-directional consent→lead foreign key
- Five P4 permissions (`sales_brain.chat`, `conversations.read`, `conversations.read_all`, `leads.capture`, `leads.manage`) seeded owner 5 / admin 5 / agent 3, with an exact-set refusal check; downgrade removes exactly `5:13`
- `app/crypto`: AES-256-GCM field encryption with tenant/table/column/row AAD, per-tenant HKDF blind indexes and request HMACs, a key-file provider (owner-only permissions, no plaintext fallback), and `python -m app.crypto.check_keys [--verify]` for key census and restore verification
- `DATA_KEYS_FILE` setting and `GET /health/keys`; `compose.brain.yaml` overlay for the read-only key mount
- Schema integration and crypto test suites, and a regression test for the existing GUC/RLS boundary

### Added (Part 1: foundation)
- Git repository with `.gitignore`, `.dockerignore` and `.env.example`
- Minimal FastAPI app with `GET /health` and a pytest test
- `backend/pyproject.toml` with Ruff, Pyright, Pytest and coverage configuration
- Locked dependencies (`requirements.lock`, `requirements-dev.lock`) via pip-tools
- Single-stage Dockerfile (python:3.11-slim, non-root user, health check)
- `compose.yaml` with api, postgres and redis, health checks and named volumes
- GitHub Actions workflow: lint, format check, type check, tests, dependency audit, Docker build

### Added (Phase 1 and 2)
- Settings loaded from environment, with the password hidden when printed
- SQLAlchemy engine and session factory, and a transaction-local tenant context helper
- `GET /health/db` that returns 503 when the database is down
- Alembic with the database URL taken from Settings
- Migrations 0001 to 0004: tenants table, `app_runtime` role, `tenant_settings` with Row-Level Security, runtime INSERT on tenants
- API connects as `app_runtime`, never as the owner role
- Row-Level Security integration tests, also run in CI with a Postgres service
- `POST /tenants` and `GET /tenants/{slug}` protected by a temporary platform admin token
- Migration 0005: append-only `audit_events` table (insert-only runtime role, triggers block update, delete and truncate)
- `POST /tenants` now writes an audit event in the same transaction as the tenant
- Migration 0006: Row-Level Security on `tenants` (own tenant for tenant contexts, platform admin flag for admin endpoints)
- CI: coverage floor, migration checks, Bandit, Gitleaks, Trivy and a Docker Compose integration test
- Owner credentials moved to a one-off `migrate` service, which also sets the runtime role password
- Request IDs, JSON logging with secret redaction, and `LOG_LEVEL`
- Keycloak 26.8.4 in local Compose (`auth` profile) with its own database, a secret-free realm export and TOTP for the `mfa-required` role
- Keycloak access token validation (`app/auth/`), a `require_user` dependency and `GET /auth/me`. Mapping `(issuer, subject)` to `users` moved from P2-5 to P2-6
- Migration 0007: identity tables with Row-Level Security
- Migration 0008: the runtime role can read system roles and look up users by `(issuer, subject)`
- Migration 0009: `owner`, `admin` and `agent` system roles
- Migration 0010: `app_platform` database role for the platform admin endpoints (`APP_PLATFORM_PASSWORD`); `app_runtime` can no longer create or list tenants
- Migration 0011: append-only `security_events` table; every authenticated 403 is stored
- Migration 0012: `app_owner`, not a superuser, owns the schema and runs later migrations; `app_maintenance` is reserved. New `db-bootstrap` service, `APP_OWNER_PASSWORD`, a migration guard and a checked rollback
- Migration 0013: every tenant has a settings row, positive retention days, narrower rights on `tenant_settings`
- `GET /tenants`, `PATCH /tenants/{slug}` and `PATCH /tenants/{tenant_id}/settings`
- Rate limits in Redis for wrong admin and login tokens, user requests and denied requests; `GET /health/redis`; `TRUSTED_PROXY_IPS`
- Migration 0014: `app_maintenance` may delete expired `audit_events` rows under the table trigger (365-day floor); `audit-purge` one-off service, `APP_MAINTENANCE_PASSWORD`
- Migration 0015: business data tables (`business_profiles`, `products`, `services`, `product_prices`, `business_hours`) with forced RLS and four new permissions; `db-bootstrap` installs `btree_gist`; the fingerprint skips superuser-owned extensions, operators and types
- Business data API: business profile, business hours with an opening-status query, products, services, price history with effective prices, and a catalog; plus the shared read-only queries in `app/business/queries.py` for the sales agent
- `require_permission` authorization dependency and `GET /tenants/{tenant_id}/settings`
