# Changelog

All notable changes to this project are recorded here.

## [Unreleased]

### Added (Part 1: foundation)
- Git repository with `.gitignore`, `.dockerignore` and `.env.example`
- Minimal FastAPI app with `GET /health` and a pytest test
- `backend/pyproject.toml` with Ruff, Pyright, Pytest and coverage configuration
- Locked dependencies (`requirements.lock`, `requirements-dev.lock`) via pip-tools
- Single-stage Dockerfile (python:3.11-slim, non-root user, health check)
- `compose.yaml` with api, postgres and redis, health checks and named volumes
- GitHub Actions workflow: lint, format check, type check, tests, dependency audit, Docker build
