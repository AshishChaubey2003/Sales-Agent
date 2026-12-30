import { useEffect, useState } from "react";
import { ApiError } from "../api/client";
import type { WidgetKey } from "../api/types";
import { Async, Badge, Card, ConfirmDialog, ErrorState, PageHeader } from "../components/ui";
import { useResource } from "../hooks/useResource";
import { useWorkspace } from "../workspace";
import { buildSnippet, checkOrigin, validateOptions, type SnippetOptions } from "./snippet";

function CopyButton({ text, label }: { text: string; label: string }) {
  const [state, setState] = useState<"idle" | "done" | "failed">("idle");
  return (
    <button
      type="button"
      className="btn small"
      onClick={() => {
        navigator.clipboard.writeText(text).then(
          () => setState("done"),
          () => setState("failed"),
        );
      }}
    >
      {state === "done" ? "Copied" : state === "failed" ? "Copy failed — select and copy manually" : label}
    </button>
  );
}

function Connection({ w, reload }: { w: WidgetKey; reload: () => void }) {
  const { api } = useWorkspace();
  const [origins, setOrigins] = useState<string[]>(w.allowed_origins);
  const [draft, setDraft] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<"rotate" | "disable" | null>(null);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- adopt the server's normalised list after each save/reload
    setOrigins(w.allowed_origins);
  }, [w]);

  const send = async (body: Parameters<typeof api.updateWidget>[0], done: string) => {
    setBusy(true);
    setErr(null);
    setSaved(null);
    try {
      await api.updateWidget(body);
      setSaved(done);
      reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError("network", 0));
    } finally {
      setBusy(false);
      setConfirm(null);
    }
  };

  const add = () => {
    const p = checkOrigin(draft);
    if (p !== null) return setProblem(p);
    if (origins.length >= 20) return setProblem("At most 20 origins are allowed.");
    const o = draft.trim().replace(/\/$/, "");
    if (origins.includes(o)) return setProblem("That origin is already in the list.");
    setOrigins([...origins, o]);
    setDraft("");
    setProblem(null);
  };
  const dirty = JSON.stringify(origins) !== JSON.stringify(w.allowed_origins);

  if (!w.configured) {
    return (
      <Card title="Connect your website" sub="No widget key exists yet for this workspace.">
        <p>Create a public key so the chat widget can identify this workspace. The key is not secret: it only works from the websites you allow below.</p>
        <button type="button" className="btn primary" disabled={busy} onClick={() => void send({ rotate: true }, "Widget key created.")}>
          {busy ? "Creating…" : "Create widget key"}
        </button>
        {err !== null && <ErrorState error={err} compact />}
      </Card>
    );
  }
  return (
    <Card title="Connection" sub="Who may load the widget, and whether it is switched on.">
      <div className="stack">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <span>
            Widget is <Badge tone={w.enabled ? "ok" : "warn"}>{w.enabled ? "Enabled" : "Disabled"}</Badge>
          </span>
          <button type="button" className={`btn small ${w.enabled ? "" : "primary"}`} disabled={busy} onClick={() => (w.enabled ? setConfirm("disable") : void send({ enabled: true }, "Widget enabled."))}>
            {w.enabled ? "Disable widget" : "Enable widget"}
          </button>
        </div>

        <div>
          <span className="label">Public widget key</span>
          <div className="row">
            <code className="mono keybox">{w.public_key}</code>
            <CopyButton text={w.public_key ?? ""} label="Copy key" />
          </div>
          <p className="help">Safe to put in your page. Rotating it stops every website that still uses the old key.</p>
          <button type="button" className="btn small danger" disabled={busy} onClick={() => setConfirm("rotate")}>
            Rotate key…
          </button>
        </div>

        <div>
          <span className="label" id="origins-label">
            Allowed website origins
          </span>
          {origins.length === 0 ? (
            <p className="notice warn">No origins are allowed, so the widget will not load anywhere until you add one.</p>
          ) : (
            <ul className="origin-list" aria-labelledby="origins-label">
              {origins.map((o) => (
                <li key={o}>
                  <code>{o}</code>
                  <button type="button" className="btn small" aria-label={`Remove ${o}`} onClick={() => setOrigins(origins.filter((x) => x !== o))}>
                    Remove
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="toolbar">
            <label className="field grow">
              Add an origin
              <input
                type="url"
                value={draft}
                placeholder="https://shop.example.com"
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    add();
                  }
                }}
                aria-invalid={problem !== null}
                aria-describedby={problem ? "origin-err" : undefined}
              />
            </label>
            <button type="button" className="btn" onClick={add}>
              Add
            </button>
          </div>
          {problem !== null && (
            <p id="origin-err" className="notice bad" role="alert">
              {problem}
            </p>
          )}
          <div className="row" style={{ marginTop: 10 }}>
            <button type="button" className="btn primary" disabled={!dirty || busy} onClick={() => void send({ allowed_origins: origins }, "Allowed origins saved.")}>
              {busy ? "Saving…" : "Save origins"}
            </button>
            {dirty && (
              <button type="button" className="btn" onClick={() => setOrigins(w.allowed_origins)}>
                Discard changes
              </button>
            )}
          </div>
        </div>
        {saved !== null && (
          <p className="notice ok" role="status">
            {saved}
          </p>
        )}
        {err !== null && <ErrorState error={err} compact />}
      </div>
      {confirm === "rotate" && (
        <ConfirmDialog title="Rotate the widget key?" confirmLabel="Rotate key" danger busy={busy} onConfirm={() => void send({ rotate: true }, "Widget key rotated. Update the snippet on your website.")} onCancel={() => setConfirm(null)}>
          <p>A new key is issued and the old one stops working immediately. Every website using the old snippet will lose its chat widget until you paste the new snippet.</p>
        </ConfirmDialog>
      )}
      {confirm === "disable" && (
        <ConfirmDialog title="Disable the widget?" confirmLabel="Disable" danger busy={busy} onConfirm={() => void send({ enabled: false }, "Widget disabled.")} onCancel={() => setConfirm(null)}>
          <p>Visitors will no longer be able to start chats from your websites. Existing conversations stay in the inbox.</p>
        </ConfirmDialog>
      )}
    </Card>
  );
}

function Installer({ w }: { w: WidgetKey }) {
  const { tenantId, config } = useWorkspace();
  const [title, setTitle] = useState("");
  const [welcome, setWelcome] = useState("");
  const [accent, setAccent] = useState("#f26a1b");
  const [position, setPosition] = useState<SnippetOptions["position"]>("bottom-right");
  const [voice, setVoice] = useState(true);
  const [scriptUrl, setScriptUrl] = useState(config.widgetScriptUrl || "https://YOUR_WIDGET_HOST/widget.js");
  const [apiUrl, setApiUrl] = useState(config.widgetApiUrl || "https://YOUR_API_HOST");
  const problems = validateOptions({ title, welcome, accent });
  const snippet = buildSnippet({ scriptUrl, apiUrl, tenantId, publicKey: w.public_key ?? "YOUR_WIDGET_KEY", title, welcome, accent, position, voice });
  const placeholder = /YOUR_/.test(scriptUrl + apiUrl);

  return (
    <Card title="Install on your website" sub="Customise the look, then copy the snippet into your site just before </body>.">
      <div className="notice info" role="note" style={{ marginBottom: 14 }}>
        Title, welcome message, colour and position are <strong>not stored on the server</strong>. They only exist as attributes in the snippet below, so changes here take effect after you paste a new snippet.
      </div>
      <div className="grid two">
        <div className="stack">
          <label className="field">
            Widget title
            <input type="text" value={title} maxLength={60} onChange={(e) => setTitle(e.target.value)} placeholder="Chat with us" />
          </label>
          <label className="field">
            Welcome message
            <textarea value={welcome} maxLength={280} rows={3} onChange={(e) => setWelcome(e.target.value)} placeholder="Hi! Ask me anything about our products." />
          </label>
          <div className="toolbar">
            <label className="field">
              Accent colour
              <span className="row">
                <input type="color" aria-label="Pick accent colour" value={ACCENT_OK(accent) ? accent : "#f26a1b"} onChange={(e) => setAccent(e.target.value)} />
                <input type="text" value={accent} onChange={(e) => setAccent(e.target.value)} aria-label="Accent colour hex" style={{ width: 110 }} />
              </span>
            </label>
            <label className="field">
              Launcher position
              <select value={position} onChange={(e) => setPosition(e.target.value as SnippetOptions["position"])}>
                <option value="bottom-right">Bottom right</option>
                <option value="bottom-left">Bottom left</option>
              </select>
            </label>
          </div>
          <label className="check">
            <input type="checkbox" checked={voice} onChange={(e) => setVoice(e.target.checked)} /> Show voice controls (microphone and read-aloud)
          </label>
          <label className="field">
            Widget script URL
            <input type="url" value={scriptUrl} onChange={(e) => setScriptUrl(e.target.value)} />
          </label>
          <label className="field">
            API base URL used by the widget
            <input type="url" value={apiUrl} onChange={(e) => setApiUrl(e.target.value)} />
          </label>
          {problems.map((p) => (
            <p key={p} className="notice bad" role="alert">
              {p}
            </p>
          ))}
        </div>
        <div className="stack">
          <span className="label">Snippet</span>
          <pre className="snippet" tabIndex={0} aria-label="Embed snippet">
            {snippet}
          </pre>
          <div className="row">
            <CopyButton text={snippet} label="Copy snippet" />
          </div>
          {placeholder && <p className="notice warn">The script and API URLs are placeholders. No public widget host exists yet: replace them with the addresses where you deploy the widget and API.</p>}
          {!w.configured && <p className="notice warn">Create a widget key first; the snippet shows a placeholder key until then.</p>}
          <ol className="steps">
            <li>Add your website's origin to “Allowed website origins” and save.</li>
            <li>Paste the snippet before the closing &lt;/body&gt; tag of every page that should show the chat.</li>
            <li>Reload your site and open the chat bubble to confirm it connects.</li>
          </ol>
        </div>
      </div>
    </Card>
  );
}

const ACCENT_OK = (v: string) => /^#[0-9a-fA-F]{6}$/.test(v);

export function WidgetSettings() {
  const { api } = useWorkspace();
  const [res, reload] = useResource((s) => api.widget(s), [api]);
  return (
    <>
      <PageHeader title="Widget settings" subtitle="Connect the chat widget to your website and copy the install snippet." />
      <div className="content pull stack">
        <Async res={res} retry={reload}>
          {(w) => (
            <>
              <Connection w={w} reload={reload} />
              <Installer w={w} />
            </>
          )}
        </Async>
      </div>
    </>
  );
}
