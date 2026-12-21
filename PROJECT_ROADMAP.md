# Project Roadmap

Statuses: NOT STARTED, IN PROGRESS, BLOCKED, VERIFIED, DEFERRED.

| Phase | Scope | Status |
|---|---|---|
| Part 1 | Repository, Docker, Compose, GitHub Actions CI, branch protection | VERIFIED |
| Phase 0 | Architecture and database design (docs merged, owner decisions recorded). Open: consent legal retention, diagram render check | IN PROGRESS |
| Phase 0 (later docs) | Audio, RAG, API and threat model docs, written when their phase starts | DEFERRED |
| Phase 1 | Backend foundation: settings, SQLAlchemy, Alembic, health checks, Redis, tests | IN PROGRESS (Redis not used by the API yet) |
| Phase 2 | Tenant and identity security: RLS, tenants API, audit, Keycloak, JWT, RBAC | IN PROGRESS (RLS and tenants API done) |
| Phase 3 | Business data and knowledge base | NOT STARTED |
| Phase 4 | LangGraph sales brain | NOT STARTED |
| Phase 5 | AI voice pipeline (including speech and noise gating) | NOT STARTED |
| Phase 6 | Human handoff | NOT STARTED |
| Phase 7 | Frontend (customer widget, admin dashboard) | NOT STARTED |
| Phase 8 | Evaluation and observability | NOT STARTED |
| Phase 9 | Production hardening | NOT STARTED |
| Phase 10 | AWS deployment and DevOps practice | NOT STARTED |

A later phase starts only after the previous phase is verified.
