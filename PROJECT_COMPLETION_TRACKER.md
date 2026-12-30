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

## P1-CI: CI hardening

Merged as PR #28 (merge commit 41748ea) on 2026-12-29. Checks: https://github.com/AshishChaubey2003/Sales-Agent/pull/28/checks (final head 6b2b72f, all 4 jobs green).

| Item | Status | Evidence |
|---|---|---|
| Coverage floor 95 percent | VERIFIED | `fail_under = 95` in pyproject.toml; locally 96.79 percent passed and `--cov-fail-under=99` failed as expected; job "Lint, types, tests, audit" green in PR #28 |
| Migrations up, down, up with security assertions | VERIFIED | scripts/check_migrations.sh checks one alembic head, app_runtime NOSUPERUSER/NOBYPASSRLS, forced RLS on tenants and tenant_settings, runtime INSERT-only on audit_events; passed locally on PostgreSQL 16 and in CI |
| Bandit, pinned and reproducible | VERIFIED | backend/requirements-security.txt (bandit 1.9.4, stevedore 5.10.0) installed with `-c requirements-dev.lock`; no findings locally and in CI |
| Gitleaks secret scan | VERIFIED | gitleaks-action v3.0.0 pinned to e0c47f4f8be36e29cdc102c57e68cb5cbf0e8d1e (SHA from git ls-remote); job "Secret scan (gitleaks)" green on full history |
| Trivy image scan (HIGH and CRITICAL, fixable) | VERIFIED | trivy-action v0.36.0 pinned to ed142fd0673e97e23eac54620cfb913e5ce36c25. First run failed on jaraco.context 5.3.0 and wheel 0.45.1 (vendored in setuptools); fixed in 6b2b72f by removing setuptools and wheel from the runtime image; "Docker image build" green afterwards |
| Docker Compose integration test | VERIFIED | job "Compose integration test" green: postgres and redis start, migrations as owner, runtime password set, API healthy, 7 smoke checks in scripts/compose_smoke.sh pass; throwaway masked secrets; cleanup uses `docker compose down` without -v |
| Existing CI jobs and 60 tests preserved | VERIFIED | "Lint, types, tests, audit" and "Docker image build" required checks still green; pytest 60 passed locally |
| New jobs added to required checks | VERIFIED | ruleset protect-main (id 29801086) read through the GitHub API on 2026-12-29: all four jobs required, no bypass actors |

## P2-1: owner credential separation

Merged as PR #30 (merge commit 0dd36b7, feature commit 5d0a945, 18 files) on 2026-12-29. The PR page showed "4 checks passed" at merge. Individual job results and a CI run URL were not captured, so none are recorded here. Local results below come from a throwaway PostgreSQL 16 sandbox (Python 3.13), not from GitHub CI.

| Item | Status | Evidence |
|---|---|---|
| API container has no owner credentials | VERIFIED (design and local tests) | `Settings` no longer has owner user or password; compose.yaml `api` service has no POSTGRES_USER or POSTGRES_PASSWORD; tests/test_compose_security.py parses compose.yaml; a new CI step fails if the api container env contains them. The CI step result for this PR is not individually recorded |
| Migration service sets the runtime role password | VERIFIED (local) | `python -m app.database.provision` (compose profile `migrate`) runs alembic upgrade head, then ALTER ROLE with the password from APP_RUNTIME_PASSWORD; ran locally with rc 0 |
| Runtime role stays NOSUPERUSER and NOBYPASSRLS with forced RLS | VERIFIED (local) | provision validates role flags after setting the password; scripts/check_migrations.sh assertions passed locally; no RLS or audit migration was changed |
| Safe failure when credentials are missing or equal | VERIFIED (local) | unit tests: missing or empty APP_RUNTIME_PASSWORD, runtime password equal to owner password, and missing owner password all stop with exit code 1 or 2 and print no password |
| Repeatable and rotation-safe | VERIFIED (local) | integration tests on real PostgreSQL: provision twice works, rotating the password rejects the old one, a password with special characters works |
| Tests and quality gates | VERIFIED (local) | pytest 82 passed (was 60), coverage 96.14 percent (floor 95), Ruff, Pyright and Bandit clean, actionlint clean |
| Docker Compose `migrate` path in GitHub CI | PASSED AT MERGE (job detail not recorded) | the Compose integration job runs `docker compose --profile migrate run --rm migrate`; the PR showed 4 checks passed |
| Developer note | INFO | `docker compose exec api alembic ...` no longer works; use `docker compose --profile migrate run --rm migrate` |

## P2-2: request ID, logging and error handling

Merged as PR #32 (merge commit 609b4ed, feature commit 09be92e, 11 files) on 2026-12-29. GitHub CI: pull request run https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52446697337 and main run https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52446842750 both completed successfully. Local results below come from a sandbox with PostgreSQL 16 and Python 3.13.

| Item | Status | Evidence |
|---|---|---|
| Request ID in response header, error bodies and logs | VERIFIED | app/api/middleware.py; tests/test_request_id.py; GitHub CI green |
| Request ID stored in audit_events rows | VERIFIED | unit test compares the audit parameter with the response header; local end-to-end run on real PostgreSQL showed the same ID in the response and the audit row |
| LOG_LEVEL validated and applied, JSON logs | VERIFIED | tests/test_logging_config.py |
| Secret redaction and no query string in access log | VERIFIED | unit tests; local end-to-end log contained neither the admin token nor the runtime password |
| Non-ASCII admin token gives 401, not 500 | VERIFIED | unit test |
| Unhandled errors return a generic 500 with request_id | VERIFIED | unit test; traceback only in logs |
| Tests and quality gates | VERIFIED (local) | pytest 104 passed, coverage 96.76 percent (floor 95), Ruff, Pyright and Bandit clean; scripts/check_migrations.sh passed |

## P2-3: identity tables

Merged as PR #34 (merge commit cb81b75, feature commit d50e3e9, 5 files) on 2026-12-29. GitHub CI: pull request run https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52448493439 and main run https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52448640596 both completed successfully. Local results below come from a sandbox with PostgreSQL 16 and Python 3.13.

| Item | Status | Evidence |
|---|---|---|
| Migration 0007: users, roles, permissions, role_permissions, memberships | VERIFIED | GitHub CI green; local up, down, up passed (scripts/check_migrations.sh) |
| Forced RLS on roles, memberships and role_permissions | VERIFIED | tests/test_identity_integration.py covers per-table isolation, no-context reads and cross-tenant writes |
| Runtime role is read-only on identity tables, no access to users | VERIFIED | integration tests expect permission denied |
| Cross-tenant role refused, roles.tenant_id unchangeable | VERIFIED | triggers in migration 0007, covered by integration tests |
| Schema lint: every table with tenant_id has forced RLS and a policy | VERIFIED | catalog query test |
| Permission codes seeded | INFO | six initial codes, not granted to any role; the list can change in a later migration |
| Read path for system roles | VERIFIED | option A decided by the owner; migration 0008 (P2-6) |
| Tests and quality gates | VERIFIED (local) | pytest 124 passed, coverage 96.76 percent (floor 95), Ruff, Pyright and Bandit clean |

## P2-4: Keycloak in local Compose

Merged as PR #39 (merge commit 1975649, feature commits 9a30b9b and 17cfb10) on 2026-12-29. GitHub CI, read through the GitHub API: on 9a30b9b (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52452929946) three jobs passed and "Secret scan (gitleaks)" failed on two false positives, fixed by 17cfb10. All four jobs passed on 17cfb10 (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52461510159) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52461752828). The first tracker entry was merged as PR #40 (merge commit 2aad143), and all four jobs passed on main (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52462524095).

| Item | Status | Evidence |
|---|---|---|
| Keycloak 26.8.4 behind the `auth` profile with its own database | VERIFIED | Compose integration test on 9a30b9b; healthy on the owner's Windows machine |
| Realm export without users, passwords or keys; import into an empty database | VERIFIED | compose tests and scripts/keycloak_smoke.sh in CI |
| TOTP required for the `mfa-required` role | VERIFIED (sandbox) | real login flow against Keycloak 26.8.4 with its embedded database |
| Gitleaks ignore for the JDBC address | INFO | .gitleaksignore holds two fingerprints tied to commit 9a30b9b |
| Changing a password in .env after the first start | INFO | existing database and admin passwords do not change; hit locally and fixed without deleting volumes |
| Giving `mfa-required` to owners and administrators | NOT STARTED | manual; Keycloak does not know the PostgreSQL memberships |
| MFA evidence (acr or amr) checked by the API | NOT STARTED | test tokens had no amr claim; not checked in P2-5 or P2-6 (out of scope by the owner's decision); needs its own decision |
| Production mode (TLS, secret management) | NOT STARTED | local development only |

## P2-5: Keycloak access token validation

Merged as PR #42 (merge commit fe63851, feature commit 80f772b, 18 files) on 2026-12-29. GitHub CI, read through the GitHub API: all four jobs passed on 80f772b (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52464545299) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52464824698).

Roadmap change approved by the owner on 2026-12-29: P2-5 covers token validation only. Mapping `(issuer, subject)` to `users` moved to P2-6.

| Item | Status | Evidence |
|---|---|---|
| Signature, algorithm (RS256 only), iss, aud, exp and nbf checks | VERIFIED | tests/test_auth_tokens.py; bad tokens get 401 |
| JWKS cache, key rotation and outage handling | VERIFIED | unit tests with local RSA keys and a fake key endpoint; 503 when no key was ever loaded |
| `require_user` dependency and `GET /auth/me` | VERIFIED | unit tests |
| Real Keycloak token accepted, changed signature and missing token rejected | VERIFIED | scripts/auth_smoke.py in the Compose integration test; also run in a sandbox against Keycloak 26.8.4 |
| Tests and quality gates | VERIFIED (local) | pytest 159 passed, coverage 97.64 percent (floor 95), Ruff, Pyright, Bandit, pip-audit and Gitleaks clean |
| Mapping `(issuer, subject)` to `users` | VERIFIED | done in P2-6 (PR #44) |
| Token revocation before expiry | INFO | not built; an access token works until it expires (300 seconds) |

## P2-6: authorization by membership and permission

Merged as PR #44 (merge commit 8eeacb6, feature commit c67cf2c, 13 files) on 2026-12-29. GitHub CI, read through the GitHub API: all four jobs passed on c67cf2c (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52466771590) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52467066049).

| Item | Status | Evidence |
|---|---|---|
| Migration 0008: runtime role reads system roles, no write access | VERIFIED | tests/test_authorization_integration.py as `app_runtime`; scripts/check_migrations.sh up, down, up |
| System roles stay protected even if a write grant is added later | VERIFIED | integration test; it fails when the 0007 write policy is restored |
| `require_permission`: user, active tenant, active membership, role, permission | VERIFIED | integration tests: unknown user, invited and suspended membership, suspended tenant, other tenant, unknown tenant, missing permission |
| Tenant context does not leak through a pooled connection | VERIFIED | integration test with a pool of one connection |
| `GET /tenants/{tenant_id}/settings` | VERIFIED | 200, 403 and 404 in integration tests; 401 and 403 also in the Compose integration test, the 403 with a real Keycloak token |
| Allowed request (200) with a real Keycloak token | NOT STARTED | the 200 case is tested with the user set by the test, not by a Keycloak token |
| Tests and quality gates | VERIFIED (local) | pytest 188 passed, coverage 97.85 percent (floor 95), Ruff, Pyright, Bandit, pip-audit and Gitleaks clean |
| System roles and their permissions | VERIFIED | migration 0009, next section |
| Member management API | NOT STARTED | memberships can only be created by the owner role |
| Stored record of denied requests | VERIFIED | `security_events` instead of `audit_events` (P2-8, PR #50) |

## P2-6 follow-up: system roles (migration 0009)

Merged as PR #46 (merge commit 20d1d6d, feature commit 9a60721, 7 files) on 2026-12-29. GitHub CI, read through the GitHub API: all four jobs passed on 9a60721 (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52468165053) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52468401318).

| Item | Status | Evidence |
|---|---|---|
| owner, admin and agent with exactly the approved permissions | VERIFIED | tests/test_system_roles_integration.py as `app_runtime`: every role against every permission |
| `members.manage` only for owner | VERIFIED | same tests |
| No role given to existing users, existing rows kept | VERIFIED | scripts/check_migrations.sh upgrades a database that already has rows |
| Conflicting existing role stops the migration; rollback refused while a role is in use | VERIFIED | scripts/check_migrations.sh |
| Tests and quality gates | VERIFIED (local) | pytest 214 passed, coverage 97.85 percent (floor 95), Ruff, Pyright, Bandit, pip-audit and Gitleaks clean |

## P2-7a: separate database role for platform admin

Merged as PR #48 (merge commit c884fbd, feature commit 97b8af4, 25 files) on 2026-12-29. GitHub CI, read through the GitHub API: all four jobs passed on 97b8af4 (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52469704621) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52470638321).

| Item | Status | Evidence |
|---|---|---|
| Migration 0010: `app_platform` can only create and look up tenants and append audit events | VERIFIED | tests/test_platform_role_integration.py compares every table and column right of both roles with an exact list |
| `app_runtime` cannot create or list tenants; the old admin flag grants nothing | VERIFIED | tests/test_tenants_rls_integration.py |
| Admin endpoints use `app_platform`, all others `app_runtime` | VERIFIED | integration tests without dependency overrides; Compose smoke test |
| Missing or wrong `APP_PLATFORM_PASSWORD` closes only the admin endpoints (503) | VERIFIED | scripts/platform_password_smoke.sh in the Compose integration test |
| Password differs from the owner and runtime passwords; login disabled when it is empty | VERIFIED | tests/test_provision.py and integration test |
| Tests and quality gates | VERIFIED (local) | pytest 239 passed, coverage 98.19 percent (floor 95), Ruff, Pyright, Bandit, pip-audit and Gitleaks clean |
| Set up on the owner's Windows machine | VERIFIED | owner's terminal output on 2026-12-29: migrations 0007 to 0010 applied, API healthy, GET /tenants/setup-check with the admin token returned 404 (Tenant not found) |

## P2-8: security events for denied requests

Merged as PR #50 (merge commit 6d8a974, feature commit 5125505, 11 files) on 2026-12-29. GitHub CI, read through the GitHub API: all four jobs passed on 5125505 (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52473226394) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52473564705).

Scope decided by the owner on 2026-12-29 (option A): authenticated 403 denials only.

| Item | Status | Evidence |
|---|---|---|
| Migration 0011: append-only `security_events` | VERIFIED | tests/test_security_events_integration.py; scripts/check_migrations.sh |
| `app_runtime` can only insert four columns; `app_platform` has no access | VERIFIED | exact rights list in tests/test_platform_role_integration.py |
| One event per 403 with user, target tenant, permission, time and request ID | VERIFIED | integration tests; Compose integration test with a real Keycloak token |
| No event for 200 and 401 | VERIFIED | integration tests |
| A failed insert still answers 403 without database details | VERIFIED | integration test |
| Tests and quality gates | VERIFIED (local) | pytest 260 passed, coverage 98.24 percent (floor 95), Ruff, Pyright, Bandit, pip-audit and Gitleaks clean |
| Identity of a denied user without a row in `users` | NOT STARTED | `user_id` is null; the token's subject is not stored |
| Reading events and retention purge | NOT STARTED | only the owner role can read them; `security_events` has no retention yet (P2-9 covers `audit_events` only) |
| Migration 0011 on the owner's Windows machine | VERIFIED | owner's terminal output on 2026-12-29: `alembic_version` was 0011 |

## P2-7b: non-superuser schema owner

Merged as PR #52 (merge commit e9be824, head commit 646de7d, 37 files) on 2026-12-29. GitHub CI, read through the GitHub API: the "Lint, types, tests, audit" job failed on the first two pushes (3d190d7: a long comment line; cbfd248: a newer pg_restore on the CI runner) and all four jobs passed on 646de7d (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52480760979) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52481837931). Decisions D1 to D7 approved by the owner on 2026-12-29.

| Item | Status | Evidence |
|---|---|---|
| Migration 0012: `app_owner` owns 10 tables and 4 functions; `app_maintenance` has nothing | VERIFIED | tests/test_owner_migrations_integration.py; scripts/check_migrations.sh compares rows, schema and grants |
| Guard: superuser up to 0012, `app_owner` after it, whole path checked first | VERIFIED | tests for every bypass found on 2026-12-29 |
| Fingerprint before Alembic runs as superuser | VERIFIED | tests/test_fingerprint_integration.py plants 39 kinds of change |
| Rollback, repeated upgrade, backup and restore | VERIFIED | scripts/check_migrations.sh; scripts/owner_rollback_smoke.sh on `postgres:16-alpine` in the Compose job |
| Separate `db-bootstrap` and `migrate`; API has neither password | VERIFIED | tests/test_compose_security.py and the Compose job |
| Tests and quality gates | VERIFIED | pytest 363 passed, coverage 97.15 percent (floor 95) in CI |
| On the owner's Windows machine | VERIFIED | approved by the owner; terminal output on 2026-12-29: backup restored into a throwaway container with an identical dump checksum (26 rows), 0012 applied, data checksum before and after identical, 10 tables owned by `app_owner`, `persist_check` left with `app_user`, API healthy, admin endpoint returned 404 (Tenant not found) |
| Audit data safe from `app_owner` | DEFERRED | accepted limit: it can disable triggers through schema changes |
| Removing `X-Admin-Token` | NOT STARTED | separate item; needs a Keycloak platform-admin login |

## P2-10: tenant APIs

Merged as PR #55 (merge commit fff9538, feature commit 06bb3d8, 18 files) on 2026-12-29. GitHub CI, read through the GitHub API: all four jobs passed on 06bb3d8 (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52485604089) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52485976837).

| Item | Status | Evidence |
|---|---|---|
| Tenant, settings and audit event are created together or not at all | VERIFIED | tests/test_tenant_management_integration.py |
| Migration 0013: missing settings rows, positive retention days, narrower rights | VERIFIED | integration tests on older data; exact rights list in tests/test_platform_role_integration.py; scripts/check_migrations.sh |
| Going back from 0013 gives exactly 0012 | VERIFIED | fingerprint comparison in tests and scripts/check_migrations.sh |
| `GET /tenants` with paging and status filter | VERIFIED | integration tests; Compose smoke test |
| `PATCH /tenants/{slug}`: suspend and activate, audited | VERIFIED | integration tests show access stops on the next request; Compose smoke test |
| `PATCH /tenants/{tenant_id}/settings`, audited with old and new value | VERIFIED | integration tests with owner, admin and agent |
| `retention_audit_days` and `voice_recording_enabled` closed in API and database | VERIFIED | integration tests |
| Tests and quality gates | VERIFIED (local) | pytest 403 passed, coverage 97.11 percent (floor 95), Ruff, Pyright, Bandit, pip-audit and Gitleaks clean |
| Migration 0013 on the owner's Windows machine | VERIFIED | approved by the owner; backup `before-0013.dump` taken first; terminal output on 2026-12-29: `alembic_version` is 0013, API healthy |
| Marking a tenant as deleted | NOT STARTED | needs an offboarding design |

## P3-1 PR B, C and D: business data API and agent read model

Merged as PR #64 (merge commit 927b1f6, feature commit b89f2a5, 21 files, one consolidated delivery approved by the owner on 2026-12-30). GitHub CI, read through the GitHub API: all four jobs passed on b89f2a5 (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52607332803) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52608183950). No new migration: 0015 already holds the schema.

| Item | Status | Evidence |
|---|---|---|
| Business profile: `GET`, `PUT`, currency, IANA timezone, contact validation | VERIFIED | tests/test_business_api_integration.py; tests/test_business_validation.py |
| Business hours: `GET`, `PUT` all seven days in one transaction, `GET /status` | VERIFIED | integration tests; upsert keeps the week whole |
| Timezone and summer-time behaviour | VERIFIED | tests/test_business_opening.py (Dublin DST change, Kolkata weekday) and an integration test |
| Products and services: list, create, read, patch, archive, no DELETE route | VERIFIED | integration tests, including `DELETE` answering 405 |
| `availability_updated_at` moves only when availability or stock changes | VERIFIED | integration test |
| Duplicate SKU and service name answer 409 | VERIFIED | integration tests, also on `PATCH` |
| Prices: multi-currency, list and discount, Decimal only, history kept | VERIFIED | integration tests; amounts travel as strings |
| `PATCH` touches only `valid_to`; amount and currency are refused | VERIFIED | integration test (422 for amount, currency, price_type) |
| Overlapping periods refused, concurrent creation safe | VERIFIED | integration tests, five parallel writes give one 201 and four 409 |
| Read model: `effective_price`, `is_open_now`, `catalog`, `business_hours` | VERIFIED | app/business/queries.py; direct tests on a real session |
| Read model never crosses tenants and never writes | VERIFIED | integration tests with two tenants and a no-tenant session |
| Prices, stock and hours come from SQL; missing data says so | VERIFIED | `price: null`, `reason` tests; descriptions carried through as data |
| Permission matrix per endpoint, denials recorded | VERIFIED | parametrised owner/admin/agent test; `security_events` row for a denied write |
| Audit row per successful write, none for failed writes | VERIFIED | integration tests for each resource and for database-level failures |
| Timestamps in responses are always UTC | VERIFIED | integration test with a `+05:30` input |
| Compose stack with a real Keycloak token | VERIFIED | scripts/auth_smoke.py business flow; scripts/compose_smoke.sh route checks |
| Tests and quality gates | VERIFIED | pytest 700 passed, coverage 98.51 percent (floor 95) in CI; Ruff, Pyright, Bandit, pip-audit, Gitleaks and Trivy clean; scripts/check_migrations.sh passed |
| On the owner's Windows machine | NOT STARTED | needs `db-bootstrap` and 0015 locally first (separate approval) |

## P3-1 PR A: business data schema (migration 0015)

Merged as PR #62 (merge commit 7f3c03a, feature commit d5445d8 plus two CI-script commits ca7147f and 7bcaf0f, 17 files) on 2026-12-29. GitHub CI, read through the GitHub API: all four jobs passed on 7bcaf0f (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52598261220) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52599242217). Decisions approved by the owner on 2026-12-29 (see DATABASE_DESIGN.md section 30). PR A is the schema only; APIs come in PR B to D.

| Item | Status | Evidence |
|---|---|---|
| Five tables with `UNIQUE (tenant_id, id)`, forced RLS and `tenant_isolation` | VERIFIED | tests/test_business_schema_integration.py; lint "every table with tenant_id is isolated" |
| Composite foreign keys stop cross-tenant prices | VERIFIED | integration test |
| Exclusion constraint against overlapping prices (`btree_gist`) | VERIFIED | integration tests: overlap rejected, adjacent allowed, discount beside list allowed, second currency rejected |
| Checks: currency, IANA timezone (trigger), amount scale, statuses, hours | VERIFIED | integration tests |
| `app_runtime` grants exact; no DELETE/TRUNCATE; prices read-only except `valid_to` | VERIFIED | tests/test_platform_role_integration.py exact lists; integration tests |
| `app_platform` and `app_maintenance` have nothing on business tables | VERIFIED | integration test |
| Four permissions and owner/admin/agent mapping with refusal of extras | VERIFIED | tests/test_system_roles_integration.py; migration self-check |
| `db-bootstrap` installs `btree_gist`; 0015 stops without it | VERIFIED | tests/test_owner_migrations_integration.py |
| Fingerprint unchanged by the extension (superuser-owned entries skipped) | VERIFIED | `fingerprint_0012.txt` loses only the superuser `plpgsql` line; scripts/check_migrations.sh |
| Up, down, up and exact 0012 after `downgrade 0012` | VERIFIED | scripts/check_migrations.sh |
| On the owner's Windows machine (`db-bootstrap`, then 0015) | NOT STARTED | separate approval, backup first |
| Tests and quality gates | VERIFIED | pytest 554 passed, coverage 97.52 percent (floor 95) in CI; Ruff, Pyright, Bandit, pip-audit, Gitleaks and Trivy clean |
| Compose stack after 0015 | VERIFIED | compose, rate limit, audit purge and owner rollback smoke scripts passed in the Compose job on the merge commit |
| APIs, agent read model | VERIFIED | P3-1 PR B to D (see the section above) |

## P2-9: audited purge of old audit rows

Merged as PR #59 (merge commit c14e744, feature commit cc1e0d1, 25 files) on 2026-12-29. GitHub CI, read through the GitHub API: all four jobs passed on cc1e0d1 (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52496995959) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52497947375). Decisions approved by the owner on 2026-12-29: 365-day hard floor, `security_events` kept, orphan rows untouched, manual Compose job, record in PostgreSQL plus JSON logs. Migration 0014, no data change.

| Item | Status | Evidence |
|---|---|---|
| Migration 0014: trigger lets only `app_maintenance` delete, only with the flag, only rows past retention and 365 days | VERIFIED | tests/test_audit_purge_integration.py; scripts/check_migrations.sh |
| UPDATE and TRUNCATE stay blocked for everyone, including the superuser | VERIFIED | integration tests; scripts/check_migrations.sh |
| `app_maintenance`: exact rights, no ownership, no memberships, login only with a password | VERIFIED | integration tests; tests/test_owner_migrations_integration.py |
| Deletes and the purge record in one transaction; failure recorded without details | VERIFIED | integration tests force a failure between delete and record |
| Exact counts across batches | VERIFIED | 1200 rows in batches of 500 |
| Purge record cannot be removed by the same or a later run | VERIFIED | integration test |
| Orphan rows and tenants without settings untouched | VERIFIED | integration tests |
| Going back from 0014 gives exactly 0012 | VERIFIED | fingerprint comparison in scripts/check_migrations.sh and tests |
| Maintenance password only in `db-bootstrap` and `audit-purge` | VERIFIED | tests/test_compose_security.py; Compose job checks the API container |
| Purge on the Compose stack | VERIFIED | scripts/audit_purge_smoke.sh in the Compose job: rights, dry run, apply with nothing expired, no password |
| Tests and quality gates | VERIFIED | pytest 494 passed, coverage 97.51 percent (floor 95) in CI; Ruff, Pyright, Bandit, pip-audit, Gitleaks and Trivy clean |
| Same server, second database: 0012 refuses while `app_maintenance` has login or rights | DEFERRED | documented limit of merged 0012; one database per server |
| On the owner's Windows machine (0014 and a new password) | VERIFIED | approved by the owner; backup `before-0014.dump` (41,010 bytes, 11 table-data entries) taken first; terminal output on 2026-12-29: `alembic_version` 0014, `app_maintenance` login on without superuser or BYPASSRLS, DELETE yes and UPDATE/TRUNCATE no, owns nothing, audit rows unchanged (2), API healthy with no owner or maintenance password in its container, dry run reported 0 rows expired and deleted nothing |
| Retention for `security_events` | NOT STARTED | separate task |
| Scheduler for the purge | DEFERRED | manual job by owner decision |

## P2-11: rate limiting

Merged as PR #57 (merge commit f13963e, feature commit c124f51, 27 files) on 2026-12-29. Limits and Redis failure rule approved by the owner on 2026-12-29. No migration. GitHub CI, read through the GitHub API: all four jobs passed on c124f51 (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52488901463) and on the merge commit (https://github.com/AshishChaubey2003/Sales-Agent/actions/runs/52489649640).

| Item | Status | Evidence |
|---|---|---|
| Four limits: admin 5 and login 30 per IP, requests 120 and denials 20 per user | VERIFIED | tests/test_rate_limit_integration.py on real Redis, locally and in CI |
| Atomic count shared by workers | VERIFIED | tests with 20 threads and with 4 processes; 4 Uvicorn workers checked by hand |
| 429 with an accurate `Retry-After` | VERIFIED | integration tests; scripts/rate_limit_smoke.sh |
| Redis down: admin 503, users continue | VERIFIED | tests/test_rate_limit.py; scripts/rate_limit_smoke.sh stopped and restarted Redis in the Compose job |
| No token, user ID or IP address in Redis | VERIFIED | integration test reads back every new key and value |
| `X-Forwarded-For` ignored unless the proxy is trusted | VERIFIED | tests/test_rate_limit.py; scripts/rate_limit_smoke.sh |
| `GET /health/redis` | VERIFIED | healthy and unhealthy tests |
| Tests and quality gates | VERIFIED | pytest 450 passed, coverage 97.43 percent (floor 95) in CI; Ruff, Pyright, Bandit, pip-audit, Gitleaks and Trivy clean |
| On the owner's Windows machine | VERIFIED | terminal output on 2026-12-29: image rebuilt, API healthy, `GET /health/redis` 200, six wrong admin tokens answered 401 401 401 401 401 429 |
| Storing 401 failures in the database | NOT STARTED | separate task |
| Redis password and TLS in production | NOT STARTED | part of the production setup |

## P0-1 and P0-2: documentation

Merged on 2026-12-29 as PR #36 (merge commit cd56b84, commit 70d6afc) and PR #37 (merge commit be916d2, commit a263b8a). CI run links and job results for these two pull requests were not captured, so none are recorded.

| Item | Status | Evidence |
|---|---|---|
| P0-1: documents brought in line with the code | VERIFIED | README, PROJECT_ROADMAP.md, DATABASE_DESIGN.md header, CHANGELOG.md, DEVOPS.md and stale tracker rows updated; PR #36 |
| P0-2: architecture, trust boundaries and data flows | VERIFIED | docs/ARCHITECTURE.md marks each part built or not built; PR #37 |
| Decision D-07 (Keycloak) | DECIDED | one realm, email and password, TOTP for tenant owners and administrators; recorded in docs/ARCHITECTURE.md |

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
| Same RLS tests in CI with a Postgres service | VERIFIED | Backend CI Pytest after PR #26: 60 passed, none skipped (39 normal plus 21 integration tests on the Postgres service), coverage 97 percent |
| Tenants API (POST /tenants, GET /tenants/slug) with platform admin token | VERIFIED | 6 unit tests (503 without token, 401 wrong token, 201, 409, 422, 404); on the real stack a created tenant was read back with 200; PR #21 (73706ae) |
| 401 and 409 on the real stack | VERIFIED | API server log on the real stack after migration 0006 showed 401, 201, 409, 200 and 404 for the five calls |
| Redis used by the API (health check) | VERIFIED | P2-11 (PR #57): rate limit counters and `GET /health/redis` |
| GET /tenants (list) | VERIFIED | P2-10 (PR #55) |
| RLS on the tenants table | VERIFIED | migration 0006 applied in Docker (alembic current 0006); 6 integration tests on real Postgres and in CI; the API still worked afterwards; PR #26 (d7bb65d). Limit: see the admin flag row below |
| Audit events (append-only) | NOT STARTED | |
| Keycloak, OIDC, JWT, RBAC | IN PROGRESS | Keycloak and realm done (P2-4); JWT validation done (P2-5); membership and permission checks done (P2-6); system roles seeded (0009); no member management yet; the platform admin token is a temporary stand-in |
| Database design review decisions | VERIFIED | owner decided on 2026-12-22: lead references its granted consent (no lead without consent), message content field-encrypted with keys outside PostgreSQL, retention defaults (leads 365 days, outbox 7 days, idempotency 24 hours, webhooks 30 days). Recorded in DATABASE_DESIGN.md sections 1, 7, 14, 15, 19 |
| Consent records legal retention | BLOCKED | needs legal review; consent rows stay immutable with no auto-purge until decided |
| DATABASE_DESIGN.md diagrams render on GitHub | IN PROGRESS | one attempt showed a browser error, not confirmed after a refresh |

## Phase 2: audit events

| Item | Status | Evidence |
|---|---|---|
| Migration 0005: append-only audit_events | VERIFIED | applied in Docker; 9 audit integration tests on real Postgres and in CI; PR #25 (42ce2cd) |
| app_runtime has INSERT only on audit_events | VERIFIED | runtime cannot SELECT, UPDATE, DELETE or TRUNCATE, cannot insert for another tenant; owner is blocked by the trigger; 9 integration tests passed on real Postgres and in CI |
| POST /tenants writes an audit event in the same transaction | VERIFIED | 3 unit tests; on the real stack the audit row showed platform_admin, tenant.create, success, detail only the slug, and it survived deleting the tenant; PR #25 |
| Audit events for denied or failed calls | IN PROGRESS | authenticated 403 denials are stored (P2-8); 401 and other failures are only logged; storing 401 is a separate task after P2-11 |
| 365-day audit purge | VERIFIED | P2-9 (PR #59): migration 0014 and the manual `audit-purge` job; applied on the owner's machine on 2026-12-29 |
| Monthly partitioning of audit_events | DEFERRED | noted in DATABASE_DESIGN.md section 20 |

## Phase 2: known gaps

| Item | Status | Evidence |
|---|---|---|
| app.platform_admin flag on tenants can be set by the runtime role itself | VERIFIED | fixed in P2-7a (PR #48): the flag no longer grants anything |
| A fully compromised API process still has platform access | DEFERRED | the process holds both database passwords; a separate admin service (option B) was not chosen |

## R6 - data retention, anonymization and maintenance worker

| Item | Status | Evidence |
|---|---|---|
| Conversation content purge (per-tenant `retention_messages_days`, `last_activity_at`, stub kept) | VERIFIED | tests/test_retention_integration.py (PostgreSQL 16) |
| Lead anonymization at 365 days and lead_events purge 365 days later; consent untouched | VERIFIED | tests/test_retention_integration.py |
| Expired idempotency key purge | VERIFIED | tests/test_retention_integration.py |
| Maintenance worker: job locks, status file, health, graceful stop, interrupted-run recovery | VERIFIED | tests/test_maintenance_worker_integration.py |
| Turn protection (lease sets `last_activity_at`; recheck under row lock; purged conversation refuses a new turn) | VERIFIED | concurrency tests with the real `claim_lease` (threads, `pg_stat_activity` wait check) |
| Audit row atomic with the work (no summary written after the fact; audit failure rolls the work back) | VERIFIED | tests/test_retention_integration.py |
| CLI dry-run default, `--apply` required, SIGTERM exit 0, advisory locks released | VERIFIED | subprocess test in tests/test_maintenance_worker_integration.py; `docker compose config` |
| Active-conversation policy (idle `active` conversations are purged) | OWNER DECISION | docs/RETENTION.md open point 1 |
| `qualification_data` anonymization | OWNER DECISION | nothing writes it; tripwire test; docs/RETENTION.md open point 2 |
| Scheduled audit purge | VERIFIED | opt-in only (`MAINTENANCE_AUDIT_PURGE_ENABLED`), default off, reuses `purge_audit` |
| Outbox (7 days) and webhook (30 days) cleanup | BLOCKED | `outbox_events` and `webhook_events` tables do not exist in the repository yet; policies recorded in docs/RETENTION.md |
| `security_events` retention | NOT STARTED | no approved period |
| Compose smoke run of `maintenance-worker` on a Docker daemon | NOT STARTED | `docker compose config` checked only; no daemon where this was built |

