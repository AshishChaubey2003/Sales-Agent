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
- PostgreSQL and Redis follow their major version. Get fixes regularly with
  `bash scripts/prod/compose.sh pull postgres redis keycloak-db`, then `deploy.sh`.

## Caddy vulnerability status (reassessed 31 Dec 2026)

`infra/caddy/Dockerfile` builds on `caddy:2.11.9-alpine`, which is the newest Caddy
release (tags stop at 2.11.9). Its compiled `/usr/bin/caddy` embeds Go stdlib 1.27.3,
`golang.org/x/net` 0.60.0 and `klauspost/compress` 1.20.1, each with HIGH denial-of-service
CVEs fixed upstream in Go 1.27.5/1.26.12, `x/net` 0.62.0/0.64.0 and `compress` 1.20.2.

**Decision: NO FIXED CADDY RELEASE EXISTS.** The `apk upgrade` line patches only Alpine OS
packages (busybox, openssl); it does not touch the Go binary, so these library CVEs remain
until Caddy itself is rebuilt against patched Go and dependencies. Caddy's `main` branch has
already moved to Go 1.27 / `x/net` 0.65.0 / `compress` 1.21.0, so the next Caddy release is
expected to clear them. We do **not** change the version or build from an unreleased commit
for a demo (no evidence of a fixed release, and an unreleased build is itself untested). CI
reports these findings on every run (non-blocking, `vuln-type: library`).

Reachability in *this* configuration (`infra/caddy/Caddyfile`), from source inspection only:

| CVE | Component | Reachable here? | Why |
|---|---|---|---|
| CVE-2026-97044 | net/http + x/net IDNA | **Yes, pre-auth** | certmagic runs `idna.Lookup.ToASCII` on the attacker's TLS SNI before matching. CPU cost grows with a long internationalized SNI |
| CVE-2026-97047 | httputil ReverseProxy trailers | Low | our only upstreams are our own `api`/`keycloak` containers, not attacker-controlled backends |
| CVE-2026-97048 / 97049 | net/http + mime/multipart | Low | Caddy streams request bodies to the upstream rather than parsing multipart; `request_body max_size 256KB` on `/api` and `/kc`; no FastCGI |
| CVE-2026-97050 | encoding/json | No | the admin API is disabled; config JSON is operator-supplied at boot, never request data |
| CVE-2026-97053 | net/http HTTPS-proxy client | Not affected | Caddy is not configured to use an `https://` forward proxy |
| CVE-2026-78661 | x/net/html | Not reached | no `templates` or `markdown` handler is configured |
| CVE-2026-116591 | klauspost/compress zstd | Not reached | `encode zstd` only *compresses responses* (`zstd.NewWriter`); the vulnerable decoder path is never used on request input |

**Required compensating controls while unpatched.** The one genuinely reachable vector,
CVE-2026-97044, is *CPU* exhaustion during the TLS handshake — it happens before any
HTTP-layer control (allow-list, `request_body max_size`, app rate limits) can apply. Two things
that look like they should help do **not**:

- a container `mem_limit` bounds memory, not CPU;
- `read_header 10s` is an I/O *deadline*, not a CPU budget. In current Go it does feed the
  TLS-handshake deadline (`min(ReadTimeout, WriteTimeout, ReadHeaderTimeout)`), so it is *not*
  purely a post-handshake HTTP timeout — but a deadline only aborts a handshake that is slow in
  wall-clock I/O; it cannot interrupt a goroutine already burning CPU inside IDNA. It therefore
  does **not** mitigate this CVE and must not be cited as doing so.

What actually limits the damage is operational: a single, low-traffic demo instance, and an
impact confined to availability (never data exposure or integrity). Accepted as a documented
risk for a demo. If this ever carries real traffic, put a TLS-terminating CDN/WAF (for example
Cloudflare) in front, or move to a fixed Caddy release as soon as one ships.

**Upgrade procedure when a fixed Caddy is released.** Change the `FROM caddy:<version>-alpine`
line in `infra/caddy/Dockerfile`, run `bash scripts/prod/deploy.sh` (which rebuilds `web` and,
because data exists, backs up first), then confirm the CI "Trivy report for the Caddy program
itself" step is clean on the new version.

## First install, updates and backup failure

`scripts/prod/deploy.sh` step 4 (`pre_migration_backup` in `scripts/prod/lib.sh`) decides
**fail-closed** whether to back up before running migrations:

- It asks the database in **two** steps: first whether the `tenants` table exists
  (`to_regclass`), and only if it does, whether it holds any row (`exists`). The two queries are
  deliberate: a single statement that both checks for the table and reads from it fails to *parse*
  on a brand-new database, because Postgres resolves the `from tenants` reference at plan time
  before the `CASE` can short-circuit, raising `relation "tenants" does not exist`.
- **No `tenants` table yet**: first-install path, nothing to back up.
- **Confirmed data** (table exists with at least one tenant): it runs `scripts/prod/backup.sh`
  first, and if that backup fails the whole deployment stops — migrations do not run.
- **Confirmed none** (table exists but is empty): first-install path, nothing to back up.
- **Anything else** — a connection error, a query failure, or an unexpected/empty answer from
  either query — stops the deployment. A transient fault can never be mistaken for an empty
  database and silently skip the backup.
- `SKIP_BACKUP=1` skips the backup even when data exists; it is used only by the restore flow,
  right after a backup has just been restored onto a fresh server.

`scripts/prod/test_deploy_backup.sh` covers all of these (table absent, empty table, populated,
table-check and data-check connection/SQL/invalid/empty failures, backup failure, and the
successful backup-then-migrate path) with no Docker; CI runs it in the production-stack job. The
real-database first-install path is exercised by the production-stack integration test, which
runs `deploy.sh` against a freshly created PostgreSQL where the `tenants` table does not yet
exist.

## Cloudflare Tunnel (public ingress)

The server publishes **no ports on its public interface**: `web` binds 80/443 to `127.0.0.1`
only, and the sole public ingress is a Cloudflare Tunnel. `cloudflared` (a profiled service in
`compose.prod.yaml`) dials **outbound** to Cloudflare and Cloudflare routes the public hostname
to Caddy over the internal `public` network. Because nothing listens on the public interface, the
origin IP cannot be reached directly and Caddy's TLS/SNI handshake is unreachable from the
internet — which is why this is the chosen mitigation for the unpatched Caddy CVE-2026-97044
above (the bug is not fixed; it is made unreachable).

Setup:

1. Point the free subdomain's nameservers at Cloudflare (Free plan) and wait for the zone to go
   Active.
2. Create a **named tunnel** in the Cloudflare dashboard (Zero Trust → Networks → Tunnels). Add a
   **public hostname** mapping your hostname to the service `https://web:443`, and under the
   hostname's TLS settings enable **No TLS Verify** (Caddy serves its own internal certificate —
   see `tls internal` in `infra/caddy/Caddyfile`). Adding the public hostname also creates the
   proxied DNS record.
3. Copy the tunnel's **connector token** into `CLOUDFLARE_TUNNEL_TOKEN` in `.env.production`
   (the env file is mode 600; the token is a bearer credential — never commit it or put it in the
   image). Pin `cloudflare/cloudflared` to a digest in `compose.prod.yaml` before production.
4. `scripts/prod/deploy.sh` starts `cloudflared` automatically whenever the token is set (via
   `--profile tunnel`); with no token it skips the tunnel and the stack has no public ingress.

On the Lightsail host, keep the firewall closed to inbound 80/443 (SSH from your own address
only) as defence in depth — the loopback bindings already keep those ports off the public
interface.

## Changing the hostname

The name is part of the login identity of every user (`issuer` in the `users` table) and of the
imported realm. Changing `PUBLIC_HOST` alone locks everybody out of their company. Decide before
step 9 of the runbook. Later it needs: the new name in the env file, the new addresses in the
Keycloak client `sales-agent-admin`, a new `first-owner` run for each owner (with
`--additional-owner`), and the new origin in the widget settings.
