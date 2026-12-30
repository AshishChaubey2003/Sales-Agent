import { useEffect, useState } from "react";
import { ApiError } from "../api/client";
import type { TenantSettings, TenantSettingsPatch } from "../api/types";
import { useAuth } from "../auth/AuthProvider";
import { Async, Card, ErrorState, NotAvailable, PageHeader } from "../components/ui";
import { useResource } from "../hooks/useResource";
import { useWorkspace } from "../workspace";

type Field = "retention_messages_days" | "retention_widget_sessions_days" | "retention_ai_traces_days" | "retention_voice_events_days";
const FIELDS: [Field, string][] = [
  ["retention_messages_days", "Chat messages"],
  ["retention_widget_sessions_days", "Widget sessions"],
  ["retention_ai_traces_days", "AI traces"],
  ["retention_voice_events_days", "Voice events"],
];

/** Mirrors the server rules (1–3650 days; voice cannot outlive messages). Server stays the authority. */
export function validateRetention(v: Record<Field, string>): string[] {
  const out: string[] = [];
  for (const [k, label] of FIELDS) {
    const n = Number(v[k]);
    if (!/^\d+$/.test(v[k].trim()) || n < 1 || n > 3650) out.push(`${label}: enter a whole number of days from 1 to 3650.`);
  }
  if (out.length === 0 && Number(v.retention_voice_events_days) > Number(v.retention_messages_days)) out.push("Voice events cannot be kept longer than chat messages.");
  return out;
}

function Retention({ s, reload }: { s: TenantSettings; reload: () => void }) {
  const { api } = useWorkspace();
  const toStr = (x: TenantSettings): Record<Field, string> => ({
    retention_messages_days: String(x.retention_messages_days),
    retention_widget_sessions_days: String(x.retention_widget_sessions_days),
    retention_ai_traces_days: String(x.retention_ai_traces_days),
    retention_voice_events_days: String(x.retention_voice_events_days),
  });
  const [v, setV] = useState(toStr(s));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- adopt server values after reload
    setV(toStr(s));
  }, [s]);
  const problems = validateRetention(v);
  const dirty = JSON.stringify(v) !== JSON.stringify(toStr(s));
  const save = async () => {
    setBusy(true);
    setErr(null);
    setSaved(false);
    const patch: TenantSettingsPatch = {};
    for (const [k] of FIELDS) patch[k] = Number(v[k]);
    try {
      await api.updateSettings(patch);
      setSaved(true);
      reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError("network", 0));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card title="Data retention" sub="How long each kind of data is kept before the cleanup job removes or anonymises it.">
      <div className="grid two">
        {FIELDS.map(([k, label]) => (
          <label className="field" key={k}>
            {label} (days)
            <input type="text" inputMode="numeric" value={v[k]} onChange={(e) => setV({ ...v, [k]: e.target.value })} />
          </label>
        ))}
      </div>
      <dl className="kv" style={{ marginTop: 12 }}>
        <dt>Audit log</dt>
        <dd>{s.retention_audit_days} days (read-only; set by the platform)</dd>
      </dl>
      {dirty && problems.map((p) => (
        <p key={p} className="notice bad" role="alert">
          {p}
        </p>
      ))}
      <div className="row" style={{ marginTop: 12 }}>
        <button type="button" className="btn primary" disabled={!dirty || problems.length > 0 || busy} onClick={() => void save()}>
          {busy ? "Saving…" : "Save retention"}
        </button>
      </div>
      {saved && (
        <p className="notice ok" role="status" style={{ marginTop: 10 }}>
          Saved.
        </p>
      )}
      {err !== null && <ErrorState error={err} compact />}
    </Card>
  );
}

export function Account() {
  const { api, tenantId } = useWorkspace();
  const auth = useAuth();
  const claims = auth.state.status === "signed_in" ? auth.state.claims : {};
  const [res, reload] = useResource((s) => api.settings(s), [api]);
  return (
    <>
      <PageHeader title="Team & account" subtitle="Your sign-in, this workspace, and its data settings." />
      <div className="content pull stack">
        <div className="grid two">
          <Card title="You">
            <dl className="kv">
              <dt>Name</dt>
              <dd>{claims.name ?? "—"}</dd>
              <dt>Email</dt>
              <dd>{claims.email ?? "—"}</dd>
              <dt>Username</dt>
              <dd>{claims.preferred_username ?? "—"}</dd>
            </dl>
            <p className="help" style={{ marginTop: 8 }}>
              Taken from your sign-in token for display only. What you may do is decided by the server on every request.
            </p>
          </Card>
          <Card title="Workspace">
            <dl className="kv">
              <dt>Workspace id</dt>
              <dd className="mono">{tenantId}</dd>
            </dl>
          </Card>
        </div>
        <Async res={res} retry={reload}>
          {(s) => <Retention s={s} reload={reload} />}
        </Async>
        <NotAvailable
          title="Team management is not available yet"
          why="The API has no endpoints to list members, assign roles or show permissions, so this dashboard cannot show or change them. Access is still enforced by the server."
          missing={["List members of a workspace and their roles", "Invite, change role and remove a member", "Return the signed-in user's permissions so the menu can adapt"]}
        />
      </div>
    </>
  );
}
