# Sales Agent 

Multi-tenant AI sales assistant platform (chat and real-time voice). This repository is built from scratch in phases.

**Current status**

| Area | State |
|---|---|
| Multi-tenant API, PostgreSQL row-level security, audit log, field encryption | Built |
| Login (Keycloak, PKCE, MFA), roles and permissions | Built |
| Sales assistant: text chat with Groq, own stage and tool logic, consent-gated lead capture, human handoff | Built |
| Customer chat page, embeddable widget, admin dashboard | Built |
| Voice | Only the browser's own speech input and read-aloud. No server-side voice (no WebRTC, no Pipecat) |
| Production setup for one server (Compose, Caddy, backups, runbook) | Built and tested in CI. **Nothing is deployed** |
| Team member management, knowledge base (RAG), LangGraph, MCP | Not built |

Production: [runbook](docs/deployment/lightsail.md), [settings and security](docs/deployment/configuration.md), [backup and restore](docs/deployment/backup-restore.md).

## Prerequisites

- Windows with PowerShell (commands below are PowerShell)
- Git
- Python 3.11
- Docker Desktop (with Docker Compose v2)

## Repository structure

    .github/workflows/backend-ci.yml   CI pipeline
    backend/
      app/main.py                      FastAPI app, includes the routers
      app/config.py                    settings from environment
      app/api/                         health and tenants endpoints
      app/database/                    engine, sessions, tenant context, audit, provisioning
      app/logging_config.py            JSON logs and secret redaction
      migrations/                      Alembic migrations (0001 to 0017)
      tests/                           unit and PostgreSQL integration tests
      pyproject.toml                   dependencies and tool configuration
      requirements.lock                pinned runtime dependencies
      requirements-dev.lock            pinned runtime + dev dependencies
    frontend/                          customer-chat (page and widget), admin-dashboard
    infra/docker/Dockerfile            API image
    infra/caddy/, infra/keycloak/      production web server and login server
    scripts/                           checks and smoke tests (CI)
    scripts/prod/                      production: secrets, deploy, backup, restore
    compose.yaml                       development stack
    compose.prod.yaml                  production stack (one server)
    .env.example                       safe configuration template
    docs/DEVOPS.md                     DevOps decisions and workflow

## Local development (without Docker)

    Set-Location "backend"
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock
    .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8001

Open http://localhost:8001/health.

## Quality checks

Run from the `backend` folder:

    .\.venv\Scripts\python.exe -m ruff check .
    .\.venv\Scripts\python.exe -m ruff format --check .
    .\.venv\Scripts\python.exe -m pyright
    .\.venv\Scripts\python.exe -m pytest
    .\.venv\Scripts\python.exe -m pip_audit -r requirements-dev.lock

To auto-format: `.\.venv\Scripts\python.exe -m ruff format .`

## Dependency management

Direct dependencies are declared in `backend/pyproject.toml`. Exact versions are pinned in lock files generated with pip-tools:

    Set-Location "backend"
    .\.venv\Scripts\python.exe -m piptools compile --strip-extras -o requirements.lock pyproject.toml
    .\.venv\Scripts\python.exe -m piptools compile --strip-extras --extra dev -o requirements-dev.lock pyproject.toml

The Docker image installs `requirements.lock` only (no dev tools). CI installs `requirements-dev.lock`.

## Environment configuration

    Copy-Item ".env.example" ".env"

Edit `.env` locally. It is ignored by Git and must never be committed. `POSTGRES_PASSWORD` is required by Compose. `API_HOST_PORT` (default `8001`) is the port published on your machine; the container always listens on 8000.

## Docker

    docker compose up -d --build     # build and start api, postgres, redis
    docker compose ps                # check health
    docker compose logs -f api       # follow API logs
    docker compose down              # stop and remove containers (data volumes are kept)

Inside the Compose network, services reach each other by service name: `postgres:5432` and `redis:6379`. `localhost` inside a container means that container itself.

Postgres and Redis ports are not published to the host. Data lives in the named volumes `postgres_data` and `redis_data`. They survive `docker compose down`. **`docker compose down -v` deletes them and all database data.**

Run a command inside the API container (this runs in Linux inside the container, not on Windows):

    docker compose exec api python -c "print('hello from the container')"

## CI

`.github/workflows/backend-ci.yml` runs on pushes to `main`, pull requests targeting `main`, and manual dispatch.

- **quality job:** locked install, Ruff lint, Ruff format check, Pyright, migration up/down/up checks, Pytest with a 95 percent coverage floor, Bandit, pip-audit
- **docker-build job:** builds the API image and scans it with Trivy (no push, no deploy)
- **secret-scan job:** Gitleaks over the full history
- **compose-integration job:** starts the stack, runs `db-bootstrap`, `migrate` and `scripts/compose_smoke.sh`, then starts Keycloak and runs `scripts/keycloak_smoke.sh`, checks the rate limits and a Redis outage with `scripts/rate_limit_smoke.sh`, runs the audit purge with `scripts/audit_purge_smoke.sh`, and last tests backup, restore and the 0012 rollback
- **production-stack job:** starts `compose.prod.yaml` with real containers and throwaway secrets: install, owner login with MFA, closed addresses, backup, update and recovery from backups (`scripts/prod_stack_smoke.sh`)

## Rate limits

Counters live in Redis and are shared by all API workers. A minute starts with the first counted request. Over the limit the API answers 429 with `Retry-After` in seconds.

| Variable | Default per minute | Counts | Per |
|---|---|---|---|
| `RATE_LIMIT_ADMIN_FAILURES` | 5 | wrong or missing `X-Admin-Token` | client IP |
| `RATE_LIMIT_LOGIN_FAILURES` | 30 | wrong or missing login token | client IP |
| `RATE_LIMIT_USER_REQUESTS` | 120 | requests with a valid login token | user |
| `RATE_LIMIT_USER_DENIALS` | 20 | 403 answers | user |

- After 5 wrong admin tokens, the correct one from that IP also waits. A valid login token is never blocked by other people's failures from the same IP.
- If Redis is down, admin endpoints answer 503 and everything else works without limits. `GET /health/redis` shows the state.
- Redis holds only SHA-256 hashes of IP addresses and user IDs, and counts. No tokens.
- Behind a load balancer, set `TRUSTED_PROXY_IPS` to its address or network. Otherwise all clients share the load balancer's IP limit. Never use `*`: any client could then fake its address.

## Logging

Logs are JSON lines. `LOG_LEVEL` accepts `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. Every response has an `X-Request-ID` header, and the same ID appears in the logs, in error bodies and in audit rows.

Permissions are limited to `contents: read`.

## Git workflow

- `main`: stable integration branch
- `feature/*`: feature branches, `fix/*`: bug-fix branches

Steps: create a branch, make changes, run local checks, push, open a Pull Request, merge only when required checks pass and the changes are reviewed.

    git switch -c feature/my-change
    git push -u origin feature/my-change

## Security precautions

- Never commit `.env`, API keys or credentials
- The API container runs as a non-root user with all Linux capabilities dropped
- Postgres and Redis are not exposed on the host
- Dependencies are pinned and audited with pip-audit
- CI uses least-privilege permissions

## Database, migrations and roles

| Role | Used by | Rights |
|---|---|---|
| `app_user` | `db-bootstrap` only | Superuser. First setup, passwords, migrations up to 0012, the `btree_gist` extension |
| `app_owner` | `migrate` | Owns the tables, runs migrations from 0013 on. Not a superuser, forced RLS applies to it |
| `app_runtime` | API | Normal endpoints, RLS applies |
| `app_platform` | API | The two platform admin endpoints |
| `app_maintenance` | `audit-purge` | Deletes expired `audit_events` rows, one tenant at a time, under the table's own trigger. Can log in only while `APP_MAINTENANCE_PASSWORD` is set |

The API container gets neither the superuser nor the `app_owner` password, and never falls back to another role.

First setup, after changing a database password, or before a migration that needs a new extension (0015 needs `btree_gist` and stops with a clear message without it):

    docker compose --profile bootstrap run --rm db-bootstrap
    docker compose --profile migrate run --rm migrate

An ordinary update with new migrations needs only `migrate`. Both are safe to run again, stop with a clear message if something is wrong, and never print a password. All database passwords must differ. `APP_PLATFORM_PASSWORD` and `APP_MAINTENANCE_PASSWORD` are optional: without them the `app_platform` and `app_maintenance` logins are disabled.

**Upgrading a database from before migration 0012:** make a backup (see `docs/DEVOPS.md`), set `APP_OWNER_PASSWORD` in `.env`, rebuild the image, then run both commands above.

To see the current migration: `docker compose --profile migrate run --rm migrate alembic current`.

Passwords are never stored in Git. Generate random, different values and keep them in `.env` (see `.env.example`).

## Audit purge

`audit_events` is append-only for everyone. The only way out is the purge, run by hand:

    docker compose --profile maintenance run --rm audit-purge                                              # counts only
    docker compose --profile maintenance run --rm audit-purge python -m app.database.purge_audit --apply   # deletes

- Per tenant, rows older than `retention_audit_days` go, and never rows younger than 365 days, whatever the setting says. The table trigger enforces both; the script only drives it.
- Each tenant is one transaction: the deletes and one `audit_events` row (`actor_type` `system`, action `audit_events.purge`, the count and the cutoff) succeed together or not at all. A failed tenant gets a `failure` row and the run exits with 1; the other tenants still run.
- Logs are JSON lines with a `run_id`, the tenant and the count. No row contents, no password.
- Rows whose tenant no longer exists are not touched. `security_events` is never touched.
- `app_maintenance` cannot update or truncate anything, and cannot read audit details.
- On a server that holds another database with migration 0014 applied, the role already has login and rights, and migration 0012 refuses to run on a new database there. Use one database per server, or run `db-bootstrap` with `APP_MAINTENANCE_PASSWORD` empty and the old database on 0013 first.

## Data retention (R6)

Retention runs as `app_maintenance` only, through the trigger doors already in migration 0016. There is no HTTP endpoint and no tenant-facing control. Every command is a dry run (counts only) unless you add `--apply`. Full policy, guarantees and limits: `docs/RETENTION.md`.

| Data | Rule |
|---|---|
| Conversation content (messages, summaries, handoff events) | Removed when `last_activity_at` is older than the tenant's `retention_messages_days` (default 180). The conversation row stays as a `purged` stub |
| Leads | Anonymized 365 days after creation: encrypted name, email, phone, both blind indexes and key ids are set to NULL |
| Lead events | Deleted 365 days after the lead was anonymized |
| Idempotency keys | Deleted once `expires_at` has passed (24 hours) |
| Consent records | Never deleted (legal review pending) |
| Audit events | Existing `audit-purge` (365-day floor). The worker runs it only if `MAINTENANCE_AUDIT_PURGE_ENABLED=true` |

One-off runs (counts only; add `--apply` to change data):

    docker compose --profile maintenance run --rm audit-purge python -m app.database.purge_conversations
    docker compose --profile maintenance run --rm audit-purge python -m app.database.purge_leads
    docker compose --profile maintenance run --rm audit-purge python -m app.database.purge_idempotency

Scheduled worker (a plain Python loop, no Celery or extra infrastructure):

    docker compose --profile maintenance up -d maintenance-worker      # dry run every MAINTENANCE_INTERVAL_SECONDS
    docker compose --profile maintenance run --rm maintenance-worker python -m app.database.maintenance_worker once --apply
    docker compose --profile maintenance run --rm maintenance-worker python -m app.database.maintenance_worker status

To let the service change data, change its `command` to end with `loop --apply`. The container healthcheck runs `maintenance_worker health` (status file fresh and no job failing three cycles in a row). It stops cleanly on SIGTERM, and a run that was killed is marked `interrupted` on the next start.

## Tenants API (temporary admin token)

| Endpoint | What it does |
|---|---|
| `POST /tenants` | Creates the tenant, its default settings and an audit event together |
| `GET /tenants` | Lists tenants by slug. `limit` (1 to 100, default 50), `status`, and `after` for the next page: send back `next_after` |
| `GET /tenants/{slug}` | One tenant |
| `PATCH /tenants/{slug}` | Sets `status` to `active` or `suspended`. Suspending stops access on the next request. A deleted tenant gives 409 |

They need the header `X-Admin-Token` to match `PLATFORM_ADMIN_TOKEN` in `.env`. If the token is not configured the endpoints return 503, and a wrong token returns 401. This is a stand-in until Keycloak.

These endpoints connect as `app_platform`. If `APP_PLATFORM_PASSWORD` is missing or wrong they return 503, and the rest of the API keeps working. After setting or changing it:

    docker compose build api
    docker compose --profile bootstrap run --rm db-bootstrap
    docker compose up -d api

## Login server (Keycloak, local development)

The API validates access tokens from this realm (see **Token validation** below). Tenant and permission checks are under **Authorization** below.

1. Add `KEYCLOAK_ADMIN_PASSWORD` and `KEYCLOAK_DB_PASSWORD` to your `.env` (see `.env.example`).
2. Start it:

       docker compose --profile auth up -d --wait keycloak

3. Admin console: <http://localhost:8080> (user `KEYCLOAK_ADMIN_USER`, default `admin`). Switch to the `sales-agent` realm.
4. Create a user under **Users** (email is the username), then set a password of at least 12 characters under **Credentials**.
5. For a tenant owner or administrator, assign the realm role `mfa-required` under **Role mapping**. Their next login asks them to set up an authenticator app (TOTP), and every login after that asks for a code. **This step is manual for now**: Keycloak does not know the memberships stored in PostgreSQL.

The realm comes from `infra/keycloak/realm-export.json`, which holds no users, passwords or keys. It is imported only when the realm does not exist yet, so editing the file does not change an existing local realm. `start-dev` and plain HTTP on `127.0.0.1` are for local development only, not for production.

## Token validation

`GET /auth/me` needs `Authorization: Bearer <access token>` and returns the token's `issuer` and `subject`.

- Accepted only: RS256 signature from the realm's keys, matching `iss`, `aud` containing `sales-agent-api`, not expired, `nbf` not in the future, and an access token (not an ID token).
- A missing or bad token gets 401. If Keycloak is not configured, or its keys were never loaded and it cannot be reached, the answer is 503.
- Signing keys are cached for 5 minutes. A new key ID triggers a reload, at most once every 30 seconds.
- A token stays valid until it expires (5 minutes), even if the user is disabled or signs out.

Check it against the running stack (needs `KEYCLOAK_ADMIN_PASSWORD` in the shell): `python scripts/auth_smoke.py`.

## Authorization

| Endpoint | Permission |
|---|---|
| `GET /tenants/{tenant_id}/settings` | `tenant_settings.read` |
| `PATCH /tenants/{tenant_id}/settings` | `tenant_settings.update` |

`PATCH` changes only the fields sent: `default_language` and the retention days for messages, widget sessions, AI traces and voice events (1 to 3650). Every change is audited with the old and new value. `retention_audit_days` and `voice_recording_enabled` cannot be changed through the API.


- The token's `(issuer, sub)` must match a row in `users`. Users are never created automatically.
- The user needs an active membership in an active tenant, and the role must hold the permission.
- 401 means the token is missing or bad. 403 covers every other refusal, including a tenant that does not exist.
- Suspending a membership takes effect on the next request.
- Each 403 adds one row to the append-only `security_events` table. 401 failures are only logged.
- No API manages members yet, and no user gets a role automatically.

| Permission | owner | admin | agent |
|---|---|---|---|
| `tenant.read` | yes | yes | yes |
| `leads.read` | yes | yes | yes |
| `tenant_settings.read` | yes | yes | no |
| `tenant_settings.update` | yes | yes | no |
| `members.read` | yes | yes | no |
| `members.manage` | yes | no | no |
| `business.read` | yes | yes | yes |
| `catalog.manage` | yes | yes | no |
| `business_hours.manage` | yes | yes | no |
| `business_profile.manage` | yes | yes | no |

The four `business` and `catalog` permissions guard the business data endpoints below.

To protect a new endpoint, put `tenant_id` in the path and add `Depends(require_permission("..."))` from `app/auth/authorization.py`.

## Business data API

All paths start with `/tenants/{tenant_id}` and need a Keycloak token plus a membership. Reads need `business.read`; writes need `catalog.manage` (products, services, prices), `business_hours.manage` or `business_profile.manage`. Every successful write adds one `audit_events` row in the same transaction, with the fields that changed; a failed write leaves neither data nor audit row. There is no DELETE anywhere: items are archived (`status=archived`) and prices are ended (`valid_to`).

| Method and path | What it does |
|---|---|
| `GET`, `PUT /business-profile` | the tenant's name, IANA timezone, ISO 4217 currency and contact. `PUT` replaces the whole profile |
| `GET`, `PUT /business-hours` | the week. `PUT` takes all seven days (0 = Monday) and writes them in one transaction |
| `GET /business-hours/status?at=` | open or closed at that moment in the profile's timezone, today's hours and the next opening |
| `GET`, `POST /products`, `GET`, `PATCH /products/{product_id}` | SKU unique per tenant, availability, stock, status. `availability_updated_at` moves when availability or stock changes |
| `GET`, `POST /services`, `GET`, `PATCH /services/{service_id}` | name unique per tenant, duration, booking, status |
| `GET`, `POST /products/{product_id}/prices`, `PATCH /products/{product_id}/prices/{price_id}` | price history. `POST` adds a period; `PATCH` may change only `valid_to`. Overlapping periods for the same item and price type are refused with 409 |
| `GET /products/{product_id}/price?at=` | the price in force then: a current discount, else the current list price, else `price: null` |
| the same four under `/services/{service_id}` | service prices |
| `GET /catalog?status=&after=&limit=&at=` | active products and services in one list with their current prices |

Lists page with `limit` and `after` (the previous page's `next_after`). Money is sent and returned as a decimal string, never a float. Timestamps are always UTC in responses, whatever the database session's time zone is.

## Business data for the sales agent

`app/business/queries.py` holds the read-only queries the API uses and the later LangGraph tools will use: `effective_price`, `is_open_now`, `catalog` and `business_hours`. They run on a session that already carries the tenant, so RLS keeps them inside one tenant.

- Prices, stock and opening hours come from these SQL queries, never from RAG or from the model's own words.
- When the data is missing, the result says so (`price: null`, `reason: "profile_missing"` or `"hours_missing"`) instead of guessing.
- Names and descriptions are tenant-written data. They are never treated as instructions to the model.

## Business data tables (migration 0015)

`business_profiles` (one row per tenant: display name, IANA timezone, ISO 4217 currency, contact), `products` (SKU unique per tenant, availability, stock, status), `services`, `product_prices` (one row per item, price type and validity period; `numeric(12,2)`; overlapping periods for the same item and type are rejected by an exclusion constraint; amounts are never updated, a new row is added instead) and `business_hours` (one row per weekday, 0 = Monday). All five have forced RLS with `tenant_isolation`, composite foreign keys so a price can never point at another tenant's item, and `app_runtime` may select, insert and update listed columns only: no delete, no truncate, no change of `id`, `tenant_id`, `created_at` or of a price's amount. `app_platform` and `app_maintenance` have no rights on them.

## Tests

From the `backend` folder, `python -m pytest -q` runs the normal tests. Integration tests (Row-Level Security, audit, provisioning, identity tables) need a real Postgres and are skipped unless `INTEGRATION_DB=1`. Rate limit tests need a real Redis and `INTEGRATION_REDIS=1`. CI runs both against service containers.

## P4 conversations, leads and encryption (migration 0016)

Migration 0016 adds the P4 Sales Brain schema (eight tenant-scoped tables) and the field-encryption foundation. It is schema + crypto only; the Sales Brain runtime and APIs are later milestones.

- **Tables:** `conversations`, `messages`, `conversation_summaries`, `consent_records`, `idempotency_keys`, `leads`, `lead_events`, `handoff_events`. All have forced RLS and the `tenant_isolation` policy, `tenant_id ... ON DELETE RESTRICT`, and no DELETE/TRUNCATE for `app_runtime`. See `docs/DATABASE_DESIGN.md` section 31.
- **Permissions:** `sales_brain.chat`, `conversations.read`, `conversations.read_all`, `leads.capture`, `leads.manage`. Owner and admin hold all five; agent holds `sales_brain.chat`, `conversations.read`, `leads.capture` (so agents chat, read their own conversations, and capture leads only through the consent-gated path, but cannot reveal lead PII or read every conversation). `leads.read` stays masked; a lead PII reveal requires `leads.manage` and is audited.
- **Encryption:** AES-256-GCM in `app/crypto` with keys in a file outside the repo (`DATA_KEYS_FILE`). `GET /health/keys` reports whether keys are configured (no material, no path). See `docs/DEVOPS.md` → "Encryption key file" and "Brain overlay". P2/P3 run without keys; the brain endpoints return 503 `not_configured` when keys are absent.
- **Running the brain locally:** `docker compose -f compose.yaml -f compose.brain.yaml up -d --wait api` with `DATA_KEYS_FILE` set in `.env`.
