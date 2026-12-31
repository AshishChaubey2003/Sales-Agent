# Sales-Agent admin dashboard

React + TypeScript + Vite single-page app for business staff. It talks only to the existing tenant-scoped admin APIs. It adds no backend code, no migration and holds no secret.

## Run

```bash
cd frontend/admin-dashboard
cp .env.example .env        # fill VITE_OIDC_ISSUER (and optionally VITE_TENANT_ID)
npm ci
npm run dev                 # http://localhost:5173, /api proxied to DEV_API_PROXY_TARGET
```

Checks: `npm run lint && npm run typecheck && npm test && npm run build && npm run check:bundle`.

## Sign-in (Keycloak)

Uses the public client `sales-agent-admin` already in `infra/keycloak/realm-export.json` (authorization code + PKCE S256, redirect `http://localhost:5173/*`, audience mapper to `sales-agent-api`). Hence the fixed dev port 5173. Access and refresh tokens live in memory only; reload re-runs a silent single sign-on redirect and returns you to the page you were on.

## API access and CORS

Admin routes have no CORS (only `/public/v1` does). The app therefore calls the API same-origin under `/api`. In dev, Vite proxies `/api` to the backend (prefix removed). In production a reverse proxy must do the same: serve the built `dist/` under `/admin/` and forward `/api/*` to the backend. `infra/caddy` does this (see `docs/deployment/lightsail.md`); nothing is deployed yet. Production builds use the base path `/admin/`, also for the login redirect; the dev server stays at `/`.

## Workspace

There is no "my workspaces" endpoint. Set `VITE_TENANT_ID` or enter the workspace id on first use. The id is only a request; the server checks membership, role and permission on every call (403 otherwise).

## Section to API map

| Section | Endpoints (under `/tenants/{id}`) | Notes |
|---|---|---|
| Overview | `GET /stats`, `GET /conversations`, `GET /handoffs` | Trend is computed from the latest 100 conversations and labelled as such |
| Conversations | `GET /conversations`, `GET /conversations/{id}` | Search is client-side over loaded rows. Customer name comes from the masked lead of that conversation |
| Leads | `GET /leads`, `GET /leads/{id}` | Reveal needs `leads.manage`, is confirmed first and audited |
| Handoffs | `GET /handoffs`, `POST .../acknowledge`, `POST .../resolve` | No assignee in the API |
| Widget settings | `GET/PUT /widget` | Title, welcome, colour, position exist only in the snippet |
| AI settings | `GET/PATCH /settings` | Only default language |
| Team & account | `GET/PATCH /settings` | Retention days; audit retention is read-only |

## Not implemented (no backend support)

- Knowledge base: no document or retrieval API.
- Team, roles, permissions: no members API (a "my permissions" endpoint would let the menu adapt).
- AI provider/model, behaviour settings, token usage and errors: not exposed.
- Server-stored widget appearance (title, welcome, accent, position): needs a migration and API; not done.
- Human reply to a visitor from the dashboard: staff `POST .../messages` feeds the AI brain, not the visitor.
- Conversation search, customer profile and time-series trends endpoints; handoff assignee.

## Security notes

- No secrets in the bundle (`check:bundle` and CI scan). No `dangerouslySetInnerHTML`; message text renders as text.
- Authorization is the server's: sections the role lacks show "No access" instead of data.
- Destructive or sensitive actions (reveal contact, rotate key, disable widget) ask for confirmation.

## Screenshots

`docs/screenshots/` were taken in a sandbox: real backend and Postgres, but a **fake login server (not Keycloak)** and a **scripted fake AI** (replies start with `[SANDBOX FAKE AI]`). Seed data is invented.
