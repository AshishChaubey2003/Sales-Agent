# Customer chat (PR 2)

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

## Screenshots
`docs/screenshots/` were captured from this app in headless Chrome against the real backend, Postgres and Redis,
**with the language model replaced by a scripted sandbox fake** (replies start with `[SANDBOX FAKE AI]`). The voice
screenshot uses a simulated recognizer because headless Chrome has no microphone. They show the UI, not real AI.
