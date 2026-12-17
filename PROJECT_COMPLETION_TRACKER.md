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
