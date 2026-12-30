import { createContext, useCallback, useContext, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { AdminApi } from "./api/client";
import { useAuth } from "./auth/AuthProvider";
import type { AppConfig } from "./config";
import { UUID_RE } from "./config";

const KEY = "sa.admin.tenant"; // a tenant id is an identifier, not a secret; access is checked by the server

interface WorkspaceApi {
  tenantId: string;
  api: AdminApi;
  config: AppConfig;
  switchWorkspace: () => void;
}
const Ctx = createContext<WorkspaceApi | null>(null);

export function useWorkspace(): WorkspaceApi {
  const v = useContext(Ctx);
  if (v === null) throw new Error("WorkspaceGate missing");
  return v;
}

export function WorkspaceGate({ config, fetcher, children }: { config: AppConfig; fetcher?: typeof fetch; children: ReactNode }) {
  const auth = useAuth();
  const [tenantId, setTenantId] = useState<string | null>(() => {
    const saved = localStorage.getItem(KEY);
    return saved !== null && UUID_RE.test(saved) ? saved : config.defaultTenantId;
  });
  const [draft, setDraft] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  const api = useMemo(
    () =>
      tenantId === null
        ? null
        : new AdminApi({ baseUrl: config.apiBase, tenantId, getToken: auth.getToken, onSignedOut: auth.expire, fetcher }),
    [tenantId, config.apiBase, auth.getToken, auth.expire, fetcher],
  );
  const switchWorkspace = useCallback(() => {
    localStorage.removeItem(KEY);
    setTenantId(null);
  }, []);

  if (tenantId === null || api === null) {
    const submit = (e: FormEvent) => {
      e.preventDefault();
      const v = draft.trim();
      if (!UUID_RE.test(v)) {
        setProblem("Enter the workspace id as a UUID, for example 123e4567-e89b-12d3-a456-426614174000.");
        return;
      }
      localStorage.setItem(KEY, v);
      setProblem(null);
      setTenantId(v);
    };
    return (
      <main className="center">
        <form className="card" onSubmit={submit} aria-labelledby="ws-title">
          <h1 id="ws-title">Choose a workspace</h1>
          <p className="muted">Enter the id of the business workspace you manage. The server only lets you in if you are a member with a role that allows it.</p>
          <label className="field">
            Workspace id
            <input type="text" value={draft} onChange={(e) => setDraft(e.target.value)} spellCheck={false} autoComplete="off" aria-invalid={problem !== null} aria-describedby={problem ? "ws-err" : undefined} />
          </label>
          {problem !== null && (
            <p id="ws-err" className="notice bad" role="alert">
              {problem}
            </p>
          )}
          <button className="btn primary" type="submit">
            Open workspace
          </button>
          <button className="btn" type="button" onClick={auth.signOut}>
            Sign out
          </button>
        </form>
      </main>
    );
  }
  return <Ctx.Provider value={{ tenantId, api, config, switchWorkspace }}>{children}</Ctx.Provider>;
}
