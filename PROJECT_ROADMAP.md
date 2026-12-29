# Project Roadmap

Statuses: NOT STARTED, IN PROGRESS, BLOCKED, VERIFIED, DEFERRED.

| Phase | Scope | Status |
|---|---|---|
| Part 1 | Repository, Docker, Compose, GitHub Actions CI, branch protection | VERIFIED |
| Phase 0 | Requirements, architecture and database design. Open: consent legal retention, diagram render check | IN PROGRESS |
| Phase 1 | Backend foundation: settings, SQLAlchemy, Alembic, health checks, tests | VERIFIED |
| Phase 2 | Tenant and identity security: RLS, tenants API, audit, request IDs, identity tables, Keycloak, JWT, RBAC, rate limiting | IN PROGRESS (Keycloak, JWT and permission checks are built; system roles, member management, rate limiting and Redis use are not) |
| Phase 3 | Business data and knowledge base | NOT STARTED |
| Phase 4 | RAG and grounded answers | NOT STARTED |
| Phase 5 | Sales brain, tools and leads | NOT STARTED |
| Phase 6 | Voice | NOT STARTED |
| Phase 7 | Shared context, human handoff and appointments | NOT STARTED |
| Phase 8 | Customer widget and admin dashboard | NOT STARTED |
| Phase 9 | Hardening, observability and load tests | NOT STARTED |
| Phase 10 | AWS and operations | NOT STARTED |

A later phase starts only after the previous phase is verified.
