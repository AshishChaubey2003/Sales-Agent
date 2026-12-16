# Voice Sales Agent V2

Multi-tenant AI sales assistant platform (chat and real-time voice). This repository is built from scratch in phases.

**Current status:** Part 1 (repository, Docker and CI foundation). The backend only exposes `GET /health`. There is no AI, RAG, voice, authentication or business logic yet.

## Prerequisites

- Windows with PowerShell (commands below are PowerShell)
- Git
- Python 3.11
- Docker Desktop (with Docker Compose v2)

## Repository structure

    .github/workflows/backend-ci.yml   CI pipeline
    backend/
      app/main.py                      FastAPI app (GET /health)
      tests/test_health.py             health endpoint test
      pyproject.toml                   dependencies and tool configuration
      requirements.lock                pinned runtime dependencies
      requirements-dev.lock            pinned runtime + dev dependencies
    infra/docker/Dockerfile            API image
    compose.yaml                       api + postgres + redis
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

- **quality job:** locked install, Ruff lint, Ruff format check, Pyright, Pytest, pip-audit
- **docker-build job:** builds the API image with the project Dockerfile (no push, no deploy)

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
