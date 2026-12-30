import { useEffect, useState } from "react";
import { ApiError } from "../api/client";
import { Async, Card, ErrorState, PageHeader } from "../components/ui";
import { useResource } from "../hooks/useResource";
import { useWorkspace } from "../workspace";

const LANGS: [string, string][] = [
  ["en", "English"],
  ["hi", "Hindi"],
  ["de", "German"],
  ["fr", "French"],
  ["es", "Spanish"],
];

export function AiSettings() {
  const { api } = useWorkspace();
  const [res, reload] = useResource((s) => api.settings(s), [api]);
  const [lang, setLang] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- adopt the loaded value
    if (res.state === "ready") setLang(res.data.default_language);
  }, [res]);

  const save = async () => {
    setBusy(true);
    setErr(null);
    setSaved(false);
    try {
      await api.updateSettings({ default_language: lang });
      setSaved(true);
      reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError("network", 0));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <PageHeader title="AI settings" subtitle="How the assistant behaves for this workspace." />
      <div className="content pull stack">
        <Async res={res} retry={reload}>
          {(s) => {
            const known = LANGS.some(([c]) => c === s.default_language);
            return (
              <Card title="Language" sub="Saved to the server through the settings API.">
                <label className="field" style={{ maxWidth: 320 }}>
                  Default language
                  <select value={lang} onChange={(e) => setLang(e.target.value)}>
                    {!known && <option value={s.default_language}>{s.default_language}</option>}
                    {LANGS.map(([c, n]) => (
                      <option key={c} value={c}>
                        {n} ({c})
                      </option>
                    ))}
                  </select>
                </label>
                <div className="row" style={{ marginTop: 12 }}>
                  <button type="button" className="btn primary" disabled={busy || lang === s.default_language} onClick={() => void save()}>
                    {busy ? "Saving…" : "Save language"}
                  </button>
                </div>
                {saved && (
                  <p className="notice ok" role="status" style={{ marginTop: 10 }}>
                    Saved.
                  </p>
                )}
                {err !== null && <ErrorState error={err} compact />}
                <dl className="kv" style={{ marginTop: 16 }}>
                  <dt>Voice recording</dt>
                  <dd>{s.voice_recording_enabled ? "Enabled" : "Off"} (read-only; set by the platform)</dd>
                </dl>
              </Card>
            );
          }}
        </Async>
        <Card title="Model and behaviour">
          <div className="notice info" role="note">
            The API does not report which AI provider or model is used, or expose behaviour options, usage or provider errors, so none are shown. Provider keys are server-side only and never reach this app.
          </div>
        </Card>
      </div>
    </>
  );
}
