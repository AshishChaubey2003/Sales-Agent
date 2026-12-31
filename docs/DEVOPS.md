# DevOps Guide

Decisions and workflow for the Part 1 foundation.

## Decisions and reasons

| Area | Decision | Reason |
|---|---|---|
| Python | 3.11 locally and in Docker and CI | One version everywhere avoids "works on my machine" |
| Dependencies | pip-tools lock files (`requirements.lock`, `requirements-dev.lock`) | Exact, reproducible versions with plain pip |
| Docker image | Single-stage `python:3.11-slim` | No compiled dependencies yet, so multi-stage adds complexity without benefit. Revisit when heavy libraries arrive |
| Image contents | Runtime lock only | Dev tools (Ruff, Pytest) stay out of the image |
| Container user | Non-root (uid 10001) | Limits damage if the app is compromised |
| Compose | api, postgres, redis; one-off db-bootstrap, migrate, audit-purge | Postgres holds the data, Redis holds the rate limit counters |
| Production | `compose.prod.yaml`, a separate file | An overlay cannot remove the development ports. One server, Caddy in front, allow-listed paths |
| Host ports (development) | Only the API is published (default 8001) | Database and cache are not reachable from outside Docker |
| CI | GitHub Actions, `contents: read` only | Least privilege, no deploy, no registry push |

## Docker and Compose

- The build context is the repository root and the Dockerfile is `infra/docker/Dockerfile`.
- Requirements are copied and installed before the application code, so code changes reuse the cached dependency layer.
- Inside the Compose network the API reaches `postgres:5432` and `redis:6379` by service name.
- `api` starts only after `postgres` and `redis` report healthy.
- Named volumes: `postgres_data`, `redis_data`. They survive `docker compose down`. `docker compose down -v` deletes them and all database data.
- Compose project name is `voice-sales-agent`. Other local projects use their own names and volumes; do not delete volumes you did not create for this project.

## Keycloak (local development)

- Services `keycloak` (pinned `26.8.4`) and `keycloak-db` are behind the `auth` profile, so a plain `docker compose up` does not start them.
- `docker compose --profile auth up -d --wait keycloak` starts both. Published only on `127.0.0.1:8080` (`KEYCLOAK_HOST_PORT`).
- Keycloak has its own Postgres and volume `keycloak_db_data`. It never touches `postgres_data`.
- The realm is imported from `infra/keycloak/realm-export.json` only if it does not exist yet.
- MFA: users with the realm role `mfa-required` must use TOTP (flow `browser-mfa`). Assigning the role is manual until the API manages users.
- The API gets `KEYCLOAK_ISSUER` (the browser address) and `KEYCLOAK_JWKS_URL` (the Compose network address) from `compose.yaml`.
- Production runs Keycloak differently (own image, `start`, HTTPS behind Caddy): see [deployment/lightsail.md](deployment/lightsail.md).
- To upgrade, change the image tag, the test that pins it, and check the Keycloak release notes.

## Local commands (PowerShell on Windows)

    docker compose build                         # build images
    docker compose up -d --build                 # start the whole stack
    docker compose ps                            # container health
    docker compose logs -f api                   # follow API logs
    docker compose down                          # stop (volumes kept)
    docker compose exec api python -c "print('ok')"   # runs inside the Linux container

Quality tools run on Windows from `backend` using the virtual environment:

    .\.venv\Scripts\python.exe -m ruff check .
    .\.venv\Scripts\python.exe -m ruff format --check .
    .\.venv\Scripts\python.exe -m pyright
    .\.venv\Scripts\python.exe -m pytest
    .\.venv\Scripts\python.exe -m pip_audit -r requirements-dev.lock

After changing dependencies in `pyproject.toml`, regenerate the lock files (see README) and rebuild: `docker compose up -d --build`.

## Audit purge (manual)

`docker compose --profile maintenance run --rm audit-purge` shows how many `audit_events` rows per tenant are older than the tenant's retention (at least 365 days). Add `python -m app.database.purge_audit --apply` to delete them. Run it by hand, for example monthly; there is no scheduler. The job needs only `APP_MAINTENANCE_PASSWORD`, which must differ from the other passwords. Take a backup first if in doubt: a deleted audit row cannot be recreated.

## Database backup and restore (development)

For the production server use [deployment/backup-restore.md](deployment/backup-restore.md) instead.

Run as the superuser. A dump as `app_owner` stops with an error, because RLS hides rows from it. Never use `docker compose down -v`.

1. Stop the API: `docker compose stop api`
2. Write the dump inside the container, then copy it out. Redirecting binary output in PowerShell can damage the file.

       docker compose exec -T postgres pg_dump -U app_user -d voice_sales_agent -Fc -f /tmp/backup.dump
       docker compose exec -T postgres pg_dumpall -U app_user --globals-only -f /tmp/roles.sql
       docker compose cp postgres:/tmp/backup.dump "D:\Backups\backup.dump"
       docker compose cp postgres:/tmp/roles.sql "D:\Backups\roles.sql"

3. Keep both files outside the repository. `roles.sql` contains password hashes.
4. Test the restore in a separate throwaway database before relying on it.

Restore into a new, empty database or volume, never over the old one: first the roles, then `pg_restore`, then run `db-bootstrap` (it also installs `btree_gist`, which the restored `product_prices` constraint needs; `pg_restore` recreates the extension itself when the roles exist). It sets passwords again; the dump does not contain database-level CONNECT grants, which every role currently has through PostgreSQL's default.

## Applying migrations one step at a time

`migrate` runs as `app_owner` and upgrades to `head` unless you give it a target:

    docker compose --profile migrate run --rm migrate python -m app.database.migrate --target 0015

- Without `--target` it goes to `head`, as before. With it, it stops at that revision; run it again without `--target` (or with the next revision) to continue.
- Every check still runs for every target: the owner login, "the core tables belong to `app_owner`" before the first step, the migration guard on each step, and "no new object with another owner" afterwards.
- A target below the current revision does nothing. It never downgrades; use the rollback commands in this document for that.
- An unknown revision stops with `migration failed: ...` and changes nothing.
- Rebuild the image first (`docker compose build api`): the image holds the migrations, so an old image does not know newer revisions or this option. Take a backup before each step.
- Do not use `alembic upgrade <revision>` inside the container for this. It skips the ownership checks above.

## Rolling back migration 0012

Only this command, not plain Alembic:

    docker compose stop api
    docker compose --profile bootstrap run --rm db-bootstrap python -m app.database.provision --rollback-owner

- Later migrations must be rolled back first: `docker compose --profile migrate run --rm migrate alembic downgrade 0012`.
- It locks the `app_owner` login, ends its sessions, compares the stored code with `fingerprint_0012.txt`, and only then gives the tables back to `app_user` and removes both roles. Rows are not touched.
- If anything differs, it stops, lists the differences and unlocks the login. Find out who added the object before removing it.
- `DROP OWNED BY app_owner` would delete the application tables. Never use it.
- Afterwards start the matching older version of the code.

## Known local issues

- **401 from Docker Hub when pulling a public image:** stale saved login. Run `docker logout`, then pull again.
- **Port already allocated:** another container or program uses the port. Change `API_HOST_PORT` in `.env`.

## CI workflow

File: `.github/workflows/backend-ci.yml`. Triggers: push to `main`, pull requests to `main`, manual dispatch.

- Job `quality`: locked install, Ruff lint, Ruff format check, Pyright, migrations on a Postgres service container, Pytest with coverage (including the Row-Level Security integration tests), pip-audit.
- Job `docker-build`: builds the image using the project Dockerfile and scans it with Trivy. Nothing is pushed.
- Job `secret-scan`: Gitleaks over the full history.
- Job `compose-integration`: starts the stack, runs `db-bootstrap`, `migrate` and the smoke test, then imports the Keycloak realm into an empty database, checks the discovery document, and calls the API with a real token (`scripts/auth_smoke.py`).
- The `quality` job also checks migrations up, down and up, enforces the coverage floor and runs Bandit.
- The last step of `compose-integration` tests backup, restore and the 0012 rollback on `postgres:16-alpine`.
- Job `production-stack`: runs the production stack with real containers (`scripts/prod_stack_smoke.sh`) and scans the web image with Trivy. It deploys nothing. It is not a required check yet; add it to the ruleset once it has been green.
- The other four jobs are required checks in the `protect-main` ruleset.
- A failing step fails the job and the check.

### Action pinning

Actions are pinned to full commit SHAs with the version in a comment (`actions/checkout` v4.3.1, `actions/setup-python` v5.5.0). SHAs were copied with `git ls-remote` from the official repositories, not typed from memory. To update: look up the new tag SHA, replace it, and confirm CI is green in a pull request.

## Git workflow

- `main`: stable integration branch. `feature/*` and `fix/*` for work.
- Flow: branch, implement, run local checks, push, open a Pull Request, wait for green checks, review, merge.

## Branch protection (manual GitHub setup)

Status: configured and verified (ruleset `protect-main`). Rulesets are not enforced on private repositories on the free plan, so this repository is public. Required check names must match the job names exactly (`Lint, types, tests, audit`, `Docker image build`). A direct push to main is rejected with GH013. To set it up, open the repository on GitHub, then Settings, Rules, Rulesets, New ruleset, New branch ruleset:

1. Name it `protect-main`, set Enforcement to Active.
2. Target branch: default branch (`main`).
3. Enable "Restrict deletions" and "Block force pushes".
4. Enable "Require a pull request before merging".
5. Enable "Require status checks to pass" and add `Lint, types, tests, audit` and `Docker image build`.
6. Save. A required check only appears in the picker after it has run at least once.

Note: rulesets on private repositories may depend on your GitHub plan. If the option is unavailable, record it as blocked rather than assuming protection exists.

## Security baseline

- `.env` is ignored by Git; only `.env.example` is committed.
- No credentials in Dockerfile, Compose or workflow files.
- API container: non-root user, `cap_drop: ALL`, `no-new-privileges`.
- Postgres and Redis not published on the host.
- `TRUSTED_PROXY_IPS` is empty unless the API runs behind a proxy, and never `*`.
- Dependencies pinned and audited with pip-audit in CI.

## Encryption key file (P4)

P4 field encryption (leads' name/email/phone, message content, summaries, consent evidence) uses AES-256-GCM with keys held in a key file OUTSIDE the repository, pointed to by `DATA_KEYS_FILE`. The file is JSON with a `keys` section (AES-256 data keys) and an `index_root` section (HKDF roots for per-tenant blind indexes and request HMACs); each `material` is 32 random bytes, base64-encoded. Keep `current` pointing at the newest key id.

- **Permissions.** Owner-only (POSIX `0600`). The loader refuses a group- or world-readable file. On Windows set an owner-only NTFS ACL (the POSIX mode check is skipped there with a one-line warning).
- **Docker.** The key file is mounted read-only via the brain overlay (below). The default `docker compose up` does not require it; P2/P3 run without encryption keys. When keys are missing or invalid the brain/lead/conversation endpoints return 503 `not_configured` (P2/P3 are unaffected). There is no plaintext fallback.
- **Backup.** Back up the key file on EVERY rotation, to an owner-only location (for example `D:\Backups\sales-agent\keys\keys-YYYYMMDD.json`), with at least the protection of the database dumps. A database dump restored WITHOUT the matching key file leaves all PII and message content permanently unreadable — this is cryptographic erasure by design, not a failure.
- **Rotation.** Add a new data key id, set `keys.current` to it; new writes use it, old ids stay readable while any row references them. Never remove a key id that `check_keys` still finds in the database.
- **Census and restore verification.** `python -m app.crypto.check_keys` lists every key id referenced by the database (across `content_key_id`, `summary_key_id`, `evidence_key_id`, `key_id`, `blind_index_key_id`, `request_hmac_key_id`), its row count, and any id missing from the file — key material, plaintext and ciphertext are never printed. After any restore, run `python -m app.crypto.check_keys --verify`: it confirms every referenced key is present and canary-decrypts one row per data key id (tag + AAD) before you trust the restore. A non-zero exit means do not serve.

## Brain overlay (P4)

Compose profiles gate whole services, not a single volume, so the key mount lives in an overlay file rather than behind a profile on the `api` service. Run the brain with:

```
docker compose -f compose.yaml -f compose.brain.yaml up -d --wait api
```

`compose.brain.yaml` adds the read-only key mount and `DATA_KEYS_FILE=/run/keys/data-keys.json`; set `DATA_KEYS_FILE` in `.env` to the host key-file path. Without the overlay the default startup has no mandatory key expansion and P2/P3 start normally. (GROQ settings for the Sales Brain will be added to this overlay in R5.)
