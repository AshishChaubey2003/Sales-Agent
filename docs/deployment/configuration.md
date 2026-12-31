# Production settings and security

`scripts/prod/init_secrets.py` creates `.env.production` (mode 0600, ignored by Git) from
`.env.production.example`. `scripts/prod/check_env.py` checks it before every start and prints
names, never values. After a change: `bash scripts/prod/deploy.sh`.

## Settings

| Name | Meaning |
|---|---|
| `PUBLIC_HOST` | Public name without `https://`. Used by Caddy, Keycloak, the API and both frontends |
| `CHAT_TENANT_ID`, `CHAT_PUBLIC_KEY` | The company of the chat page at `/`. Public values. Rebuild `web` after a change |
| `CHAT_VOICE_LANG` | Language of the browser's speech recognition, for example `en-IN` or `hi-IN` |
| `GROQ_API_KEY`, `GROQ_MODEL` | Both are needed for answers. Only the API gets the key |
| `DATA_KEYS_FILE` | Encryption key file, outside the repository, uid 10001, mode 0600 |
| `POSTGRES_PASSWORD` | Database superuser. Only for PostgreSQL, `db-bootstrap` and `first-owner` |
| `APP_OWNER_PASSWORD`, `APP_RUNTIME_PASSWORD`, `APP_PLATFORM_PASSWORD`, `APP_MAINTENANCE_PASSWORD` | One database role each; all different |
| `KEYCLOAK_ADMIN_USER`, `KEYCLOAK_ADMIN_PASSWORD`, `KEYCLOAK_DB_PASSWORD` | Login server |
| `PLATFORM_ADMIN_TOKEN` | Creates companies. Works only inside Docker, never from the internet |
| `VISITOR_TOKEN_SECRET` | Signs chat visitors' short-lived tokens |
| `RATE_LIMIT_*` | Limits per minute, see below |
| `BACKUP_AGE_RECIPIENT`, `SECRETS_AGE_RECIPIENT` | Public keys for backups |
| `ACME_CA` | Only for tests with Let's Encrypt's staging service |

`POSTGRES_PASSWORD`, `KEYCLOAK_DB_PASSWORD` and `KEYCLOAK_ADMIN_PASSWORD` are used when a
database is created; changing them only in the file does not change the databases. The four
`APP_...` passwords are set again by every `deploy.sh`. After any change, make a new secrets
backup.

## Limits

| Setting | Default | Counts |
|---|---|---|
| `RATE_LIMIT_VISITOR_TENANT_MESSAGES` | 8 | AI messages of all visitors of one company |
| `RATE_LIMIT_VISITOR_SESSIONS` | 6 | new chats per IP address |
| `RATE_LIMIT_VISITOR_REQUESTS` | 30 | requests per visitor |
| `RATE_LIMIT_USER_MESSAGES` | 6 | AI messages per logged-in user |

They are lower than the code defaults because free Groq keys allow few requests a minute. Compare
them with the limits of your model in the Groq console. One message can need more than one
request. There is no daily limit in the app.

## Security

- **Public:** only Caddy, on 80 and 443. Databases, Redis, Keycloak and the API publish no port.
- **Allow-list:** Caddy answers only the paths named in `infra/caddy/Caddyfile`; all else is 404.
  Closed are the API documentation, the detailed health checks, `/tenants` and
  `/tenants/{slug}`, the Keycloak console, the master realm, metrics and client registration.
  Encoded, doubled or dotted spellings of a path get 400.
- **Networks:** five separate Docker networks. Only Caddy and the API can reach the internet.
- **Visitor addresses:** API and Keycloak trust `X-Forwarded-For` only from Caddy's fixed address
  (172.30.10.10). Caddy ignores what visitors send. Never use `*`. If you ever put another proxy
  or CDN in front, this has to be changed first.
- **Containers:** no root processes, all capabilities dropped (the databases keep the few they
  need to start), no new privileges, memory limits, log files of at most 3 x 10 MB each.
- **Database:** row-level security and the separate roles are unchanged. `first-owner` uses the
  superuser, like `db-bootstrap`, because the limited roles cannot see the built-in `owner`
  role; it is a job you start by hand.
- **Login:** Authorization Code with PKCE, RS256, exact redirect address, MFA for every owner.
- **Retention worker:** a dry run. It deletes nothing until you decide otherwise
  ([RETENTION.md](../RETENTION.md)).

## Known limits

- One server: if it is down, everything is down.
- No page for team members; owners are added on the command line.
- No email from Keycloak (no "forgot password"); reset passwords in the console.
- A visitor network with one shared address (an office) shares the limit of new chats.
- **Caddy 2.11.9** (the newest release on 31 Dec 2026) contains Go libraries with 8 known HIGH
  findings, mostly denial of service. No fixed Caddy release exists yet. CI reports them on every
  run. When a newer version is out, change the version in `infra/caddy/Dockerfile` and deploy.
- PostgreSQL and Redis follow their major version. Get fixes regularly with
  `bash scripts/prod/compose.sh pull postgres redis keycloak-db`, then `deploy.sh`.

## Changing the hostname

The name is part of the login identity of every user (`issuer` in the `users` table) and of the
imported realm. Changing `PUBLIC_HOST` alone locks everybody out of their company. Decide before
step 9 of the runbook. Later it needs: the new name in the env file, the new addresses in the
Keycloak client `sales-agent-admin`, a new `first-owner` run for each owner (with
`--additional-owner`), and the new origin in the widget settings.
