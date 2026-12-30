# Customer chat and embeddable widget (PR 2 and PR 3)

Responsive customer-facing chat for the Sales Agent: React + TypeScript + Vite, talking only to the existing
`/public/v1` visitor API. There is **no AI, tenant logic or authorization in the browser**: every decision is made by
the backend. Voice uses the browser's own Web Speech API and goes through the same text chat endpoint.

## Run it

```bash
cd frontend/customer-chat
npm ci
cp .env.example .env.local      # then edit; .env.local is git-ignored
npm run dev                     # http://localhost:5173
```

### Configuration (all public, build-time)

| Variable | Meaning |
| --- | --- |
| `VITE_API_BASE_URL` | Backend origin, e.g. `http://localhost:8001`. Empty = same origin (behind a reverse proxy). |
| `VITE_TENANT_ID` | The tenant UUID. An identifier only; the backend never trusts it alone. |
| `VITE_PUBLIC_KEY` | The tenant's public widget key (`GET /tenants/{id}/widget` as owner/admin). An identifier, not a secret. |
| `VITE_VOICE_LANG` | Speech language tag for recognition and read-aloud (default `en-US`, e.g. `en-IN`, `hi-IN`). |
| `VITE_REQUEST_TIMEOUT_MS` | Per-request timeout (default 60000, minimum 1000). |

Everything `VITE_*` is visible to every visitor. Never put `VISITOR_TOKEN_SECRET`, Groq keys, Keycloak or platform
admin credentials here. CI fails if those names appear in the built bundle.

### What the backend needs
1. `VISITOR_TOKEN_SECRET` (32+ characters) set, otherwise `/public/v1` answers 503.
2. A widget key for the tenant, with this app's **exact origin** in its allowed origins
   (dev: `http://localhost:5173`; production: your real `https://` origin). The browser sends `Origin` itself; the
   backend refuses anything else with a generic 403.
3. For real answers: `DATA_KEYS_FILE`, `GROQ_API_KEY`, `GROQ_MODEL`. Without them messages return 503 and the UI says
   the assistant is not available. It never invents a reply.

## Visitor session behaviour
- On load: `POST /public/v1/sessions` (tenant id + public key) then `POST /public/v1/conversations`.
- The visitor token lives **in memory only** (not localStorage, sessionStorage or cookies). Reloading the page starts
  a new visitor and a new conversation, because the backend ties a conversation to the visitor that created it.
- Token expiry (default 30 min) or any 401 stops the chat, keeps the typed draft, and offers **Start new chat**. The
  old transcript is not reachable by the new visitor; this is by backend design.
- A failed send keeps the message and offers **Retry** with the same `client_message_id`, so the backend replays the
  stored answer instead of processing twice.
- Differences from the PR brief: none in the API; the brief's "retrieve history" is used by the contract tests
  (`GET /public/v1/conversations/{id}`) while the UI shows the transcript it already holds, because the backend
  history has no timestamps.

## Voice
- Input: `SpeechRecognition` / `webkitSpeechRecognition`. The microphone is only requested after you press the mic
  button. States: idle, requesting permission, listening, processing, denied, unsupported, network error, error. The
  transcript fills the text box so you can edit it; it is **never sent automatically**.
- Output: `speechSynthesis`, **off by default** ("Read replies aloud"), with a Stop speaking button. It stops on
  unmount, when switched off, and when you start dictating.
- Browser support: Chrome and Edge (desktop and Android) work best. Safari support is partial and Firefox has no
  `SpeechRecognition`; the mic button is disabled with an explanation and text chat keeps working. In Chrome the
  recognition is performed by the browser vendor's online service, so it needs a network connection and audio may
  leave the device. The UI says so.
- Not included (future phase): server-side WebRTC, paid STT/TTS, a voice backend.

## Quality commands
```bash
npm run lint && npm run typecheck && npm test && npm run build
# optional, against a real running backend (see src/api/live.integration.test.ts)
LIVE_API_BASE_URL=... LIVE_TENANT_ID=... LIVE_PUBLIC_KEY=... LIVE_ORIGIN=http://localhost:5173 npm run test:integration
```

## Embeddable website widget (PR 3)

A business adds one `<script>` tag to its site. A floating button opens the same chat as the standalone app
(`ChatPanel` is shared, so there is no second copy of the chat, voice or API logic).

### Installation snippet

```html
<script
  src="https://YOUR_WIDGET_HOST/widget.js"
  data-tenant-id="YOUR_TENANT_UUID"
  data-tenant-key="YOUR_PUBLIC_TENANT_KEY"
  data-api-base-url="https://YOUR_API_HOST"
  async
></script>
```

`YOUR_WIDGET_HOST` and `YOUR_API_HOST` are placeholders. **No public URL exists yet**: nothing has been deployed, so
this snippet is not production-ready until `widget.js` is hosted over HTTPS and the backend is reachable.

### Configuration reference (all `data-*` attributes on the script tag)

| Attribute | Required | Meaning |
|---|---|---|
| `data-tenant-id` | yes | Tenant UUID. An identifier, not a secret. |
| `data-tenant-key` | yes | The tenant's public widget key (32+ URL-safe characters). An identifier, not a secret. |
| `data-api-base-url` | recommended | Backend base URL. `https://` only (plain `http://` only for localhost). If omitted, the origin that served `widget.js` is used. |
| `data-title` | no | Header text, plain text, max 60 characters. |
| `data-welcome` | no | First message shown before the visitor writes, plain text, max 280 characters. |
| `data-accent` | no | Button/accent colour as `#rrggbb`. Anything else is ignored. Text colour is chosen for contrast. |
| `data-position` | no | `bottom-right` (default) or `bottom-left`. |
| `data-voice` | no | `false` hides the microphone and read-aloud controls (text chat only). Default `true`. |
| `data-lang` | no | Speech language tag, default `en-US`. |

Unknown attributes are ignored. Invalid values are rejected or replaced by safe defaults and reported (setting names
only, never values) with a `sales-agent:error` event on `window` and a console warning. The widget never throws into the
host page.

JavaScript control: `window.SalesAgentWidget.open()`, `.close()`, `.destroy()`.

### What a business owner needs from their tenant setup

1. The tenant UUID and public widget key (admin API `GET/PUT /tenants/{id}/widget`; the dashboard comes in PR 4).
2. Their website's exact origin (scheme + host + port, e.g. `https://www.example.com`) in the tenant's
   **allowed origins**. A page on any other origin is refused by the backend.
3. The widget enabled for the tenant, and the backend configured with `VISITOR_TOKEN_SECRET` and a Groq key/model.
   Without a model the chat opens but replies fail with a clear "not available" message (it never invents replies).

### Architecture and trade-offs: closed Shadow DOM

`widget.js` is one self-contained script (React included, about 246 kB, 78 kB gzipped). It creates one host element
and attaches a **closed Shadow DOM** root; styles and chat markup live only inside it.

| | Shadow DOM (chosen) | iframe |
|---|---|---|
| Host CSS cannot break the widget, widget CSS cannot leak | yes | yes |
| Browser `Origin` sent to the backend | the customer's site, so the per-site allow-list works | the widget host's origin, which would defeat the allow-list |
| Microphone and speech APIs | work like any page code | need `allow="microphone"` and Permissions-Policy on every embedding site |
| Host scripts can read the DOM/JS inside | not through a closed root, but the code runs in the page, so the host is **trusted** | no (strongest isolation) |
| Size | one script | one script plus a page |

The trade-off accepted: widget code runs inside the host page, so a compromised host page could tamper with it. The
visitor token lives only in memory inside the widget, is short-lived (30 min) and only allows chat for that visitor. Host
`rem` sizing, resets and `button`/`textarea` rules do not apply inside the shadow root (all sizes use px).

Behaviour: no network call happens until the visitor first opens the chat; closing hides the panel and keeps the
conversation; the microphone and speech output stop when the panel is closed; typing in the chat does not trigger host
keyboard shortcuts; Escape closes the panel; on phones the panel is full screen.

### Security model

- Tenant id and public key are identifiers. Authorisation is the backend's: allow-listed `Origin` check, HMAC-signed
  visitor token, ownership checks and tenant isolation (PR 1). CORS is not treated as authentication.
- No server secret, Groq key or admin credential exists in the bundle. `npm run check:bundle` and CI fail the build if a
  secret name, Groq-key shape or a `localhost` URL appears in `dist/` or `dist-widget/`.
- `data-welcome`, `data-title` are rendered as text nodes (no HTML); colours and positions are allow-listed; the API
  URL must be https (or loopback http) without credentials, query or hash.
- Tokens are never written to storage, cookies, logs or error messages; requests use `credentials: "omit"`.
- Invalid key, wrong origin and disabled widget all produce the same generic refusal from the backend.

### Build and develop

```bash
npm run build          # standalone app (dist/) and widget (dist-widget/widget.js)
npm run build:widget   # widget only
npm run check:bundle   # secret / dev-URL scan of dist and dist-widget

# Example host website (fictional "Acme Furniture"; hostile CSS on purpose to prove isolation)
DEMO_TENANT_ID=... DEMO_TENANT_KEY=... DEMO_API_BASE_URL=https://your-api npm run demo
# open http://127.0.0.1:5180 (add that origin to the tenant's allowed origins)
```

`demo/index.html` states on the page that it has no AI of its own; replies come from the backend you point it at.
Production widget code contains no fake responses.

### Browser support and voice limits

Same as the chat app: text chat works in every modern browser. Voice input needs the Web Speech API (Chrome and Edge
best, Safari partial, Firefox none) and a secure (https) page; the browser may send audio to its vendor's speech service.
The host site's `Permissions-Policy` must not block `microphone`. Read-aloud is off by default and always stoppable.
Unsupported or denied microphones fall back to typing with a clear message.

### Troubleshooting

| Symptom | Likely cause |
|---|---|
| No button appears | Script blocked or 404 (check Network tab); invalid `data-*` (see console warning `invalid_config` or the `sales-agent:error` event); ad blocker |
| "This chat is not available from here" | Page origin not in the tenant's allowed origins, wrong tenant id/key, or widget disabled |
| "Could not reach the server" | `data-api-base-url` wrong, backend down, or mixed content (https page calling http API) |
| Replies say the assistant is not set up | Backend has no model/Groq key configured |
| Microphone button disabled | Browser has no Web Speech support |
| Two widgets | Not possible: a second script tag is ignored and reports `duplicate` |

## Screenshots
`docs/screenshots/` were captured from this app in headless Chrome against the real backend, Postgres and Redis,
**with the language model replaced by a scripted sandbox fake** (replies start with `[SANDBOX FAKE AI]`). The voice
screenshot uses a simulated recognizer because headless Chrome has no microphone. They show the UI, not real AI.

### Widget screenshots (PR 3)

Taken in headless Chrome on the example host page against the sandbox backend. **Replies marked `[SANDBOX FAKE AI]`
come from a scripted stand-in model, not a real AI.** The voice screenshot uses a simulated recognizer (no microphone
in headless Chrome).

- `docs/screenshots/widget-01-desktop-launcher.png` launcher on the host page
- `docs/screenshots/widget-02-desktop-open-empty.png` open, welcome text
- `docs/screenshots/widget-03-desktop-conversation.png` conversation (sandbox fake model)
- `docs/screenshots/widget-04-desktop-handoff.png` human handoff
- `docs/screenshots/widget-05-mobile-open.png` full-screen on a phone
- `docs/screenshots/widget-06-voice-simulated-transcript.png` simulated transcript in the editable box
- `docs/screenshots/widget-07-wrong-origin.png` refused origin
- `docs/screenshots/widget-08-expired-token.png` forged/expired token
- `docs/screenshots/widget-09-invalid-key.png` invalid tenant key
