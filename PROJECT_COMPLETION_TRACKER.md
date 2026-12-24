# Project Completion Tracker

Statuses: NOT STARTED, IN PROGRESS, BLOCKED, VERIFIED, DEFERRED.
Every VERIFIED item lists its evidence.

## Part 1: GitHub, Docker and CI foundation

| Item | Status | Evidence |
|---|---|---|
| Repository structure created | VERIFIED | `git ls-files` listed the expected files; commit c471a38 |
| Configuration files valid | VERIFIED | TOML parsed, YAML loaded, `docker compose config` returned ok |
| Dependency installation works | VERIFIED | `pip install -r requirements-dev.lock` succeeded, `pip check` found no broken requirements |
| Ruff lint passes | VERIFIED | "All checks passed!" locally and in GitHub Actions |
| Ruff format passes | VERIFIED | "4 files already formatted" locally and in GitHub Actions |
| Pyright passes | VERIFIED | "0 errors, 0 warnings" locally and in GitHub Actions |
| Pytest passes | VERIFIED | "1 passed" locally and in GitHub Actions |
| pip-audit executes | VERIFIED | "No known vulnerabilities found" locally and in GitHub Actions |
| Docker image builds | VERIFIED | `docker build` finished 11/11 steps locally; "Docker image build" check green on the pull request |
| API container starts, non-root | VERIFIED | `id -u` returned 10001; container reached (healthy) |
| PostgreSQL healthy | VERIFIED | `docker compose ps` showed (healthy) |
| Redis healthy | VERIFIED | `docker compose ps` showed (healthy) |
| API health endpoint works | VERIFIED | `Invoke-RestMethod http://localhost:8001/health` returned healthy |
| API reaches Compose services | VERIFIED | Python socket check reached postgres:5432 and redis:6379 |
| Persistent database volume works | VERIFIED | Row inserted, `docker compose down` (no -v), `up`, row 42 still present |
| No secrets committed | VERIFIED | `git ls-files` showed no `.env`; `git check-ignore -v .env` matched .gitignore |
| GitHub Actions workflow valid | VERIFIED | Workflow runs executed on GitHub |
| CI succeeds on GitHub | VERIFIED | Run #1 on main and both pull request checks succeeded |
| Failing check blocks CI | VERIFIED | Test PR with a deliberate unused import (commit 857dbe3): Lint, types, tests, audit failed after 21s, the Merge pull request button was disabled while both checks were marked Required. PR closed without merging |
| Branch protection / ruleset | VERIFIED | Ruleset protect-main active (repo made public, since rulesets were not enforced on the private repo). API lists deletion, non_fast_forward, pull_request and required_status_checks (Lint, types, tests, audit; Docker image build). Direct push to main was rejected with GH013 on 2026-12-17 |
| Actions pinned to commit SHAs | VERIFIED | actions/checkout pinned to v4.3.1 and actions/setup-python to v5.5.0 by commit SHA; SHAs confirmed with git ls-remote; pull request CI was green with the pinned workflow |
| Docs merged to main and CI green on main | VERIFIED | PR #1 merged (merge commit de20cc2); Backend CI run #4 on main succeeded in 21s; run #5 (commit 7f2e2a4) on main also succeeded |
| Direct pushes to main are blocked | VERIFIED | Earlier direct pushes (7f2e2a4, d4da996) happened before the ruleset was enforced. After the fix, pushing to main was rejected with GH013 |

## Phase 1 and 2: backend foundation and tenant security

| Item | Status | Evidence |
|---|---|---|
| Settings read from environment, password hidden | VERIFIED | 3 tests passed; PR #11 merged (e631bc2) |
| SQLAlchemy engine and session factory | VERIFIED | 3 tests passed, special characters in the password are URL-encoded; merged (dee9a27) |
| /health/db against real Postgres | VERIFIED | healthy and up; with Postgres stopped it returned 503 while the API stayed healthy; after restart it was healthy again and the persist_check row 42 was still there |
| Alembic with the database URL from Settings | VERIFIED | alembic upgrade head --sql ran; PR #14 merged (e42bddb) |
| Migration 0001: tenants table | VERIFIED | applied in Docker; duplicate slug and invalid status rejected by constraints; PR #15 (af392f3) |
| Migration 0002: app_runtime role | VERIFIED | rolsuper f, rolbypassrls f; INSERT, persist_check read and CREATE TABLE all permission denied; PR #16 |
| Migration 0003: tenant_settings with RLS | VERIFIED | manual test: tenant A saw only its own row, update of tenant B row changed 0 rows, insert for tenant C violated the policy; PR #17 (03827ac) |
| API connects as app_runtime | VERIFIED | pg_stat_activity showed app_runtime for the API, /health/db healthy; PR #19 (4988715) |
| RLS integration tests on real Postgres (local) | VERIFIED | 6 passed against the Docker Postgres; PR #20 (c48d653) |
| Same RLS tests in CI with a Postgres service | IN PROGRESS | workflow merged; CI Pytest summary (expected 36 passed, none skipped) not yet confirmed |
| Tenants API (POST /tenants, GET /tenants/slug) with platform admin token | VERIFIED | 6 unit tests (503 without token, 401 wrong token, 201, 409, 422, 404); on the real stack a created tenant was read back with 200; PR #21 (73706ae) |
| 401 and 409 on the real stack | IN PROGRESS | covered by unit tests; real stack output was not captured |
| Redis used by the API (health check) | NOT STARTED | the Redis container runs, the API does not use it yet |
| GET /tenants (list) | DEFERRED | needs a platform admin read path; tenants table has no RLS yet |
| RLS on the tenants table | NOT STARTED | only tenant_settings has RLS |
| Audit events (append-only) | NOT STARTED | |
| Keycloak, OIDC, JWT, RBAC | NOT STARTED | the platform admin token is a temporary stand-in |
| Database design review decisions | VERIFIED | owner decided on 2026-12-22: lead references its granted consent (no lead without consent), message content field-encrypted with keys outside PostgreSQL, retention defaults (leads 365 days, outbox 7 days, idempotency 24 hours, webhooks 30 days). Recorded in DATABASE_DESIGN.md sections 1, 7, 14, 15, 19 |
| Consent records legal retention | BLOCKED | needs legal review; consent rows stay immutable with no auto-purge until decided |
| DATABASE_DESIGN.md diagrams render on GitHub | IN PROGRESS | one attempt showed a browser error, not confirmed after a refresh |

## Phase 2: audit events

| Item | Status | Evidence |
|---|---|---|
| Migration 0005: append-only audit_events | IN PROGRESS | applied in Docker; merge pending |
| app_runtime has INSERT only on audit_events | IN PROGRESS | 9 audit integration tests passed on real Postgres: runtime cannot SELECT, UPDATE, DELETE or TRUNCATE; cannot insert for another tenant; owner is blocked by the trigger |
| POST /tenants writes an audit event in the same transaction | IN PROGRESS | 3 unit tests passed; on the real stack one audit row existed after creating a tenant and survived deleting the tenant |
| Audit events for denied or failed calls | NOT STARTED | needs a platform-level audit path |
| 365-day audit purge | NOT STARTED | must be an audited maintenance procedure |
| Monthly partitioning of audit_events | DEFERRED | noted in DATABASE_DESIGN.md section 20 |
