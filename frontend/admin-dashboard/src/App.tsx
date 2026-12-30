import { useMemo } from "react";
import { AuthProvider, useAuth } from "./auth/AuthProvider";
import type { OidcClient } from "./auth/oidc";
import { Shell } from "./components/Shell";
import { Loading } from "./components/ui";
import { readConfig, type AppConfig } from "./config";
import { useRoute } from "./router";
import { WorkspaceGate } from "./workspace";
import { Account } from "./pages/Account";
import { AiSettings } from "./pages/AiSettings";
import { ConversationDetail, Conversations } from "./pages/Conversations";
import { Handoffs } from "./pages/Handoffs";
import { Knowledge } from "./pages/Knowledge";
import { LeadDetail, Leads } from "./pages/Leads";
import { Overview } from "./pages/Overview";
import { WidgetSettings } from "./pages/Widget";

function Routes() {
  const [section = "overview", id] = useRoute();
  let page;
  switch (section) {
    case "conversations":
      page = id ? <ConversationDetail key={id} id={id} /> : <Conversations />;
      break;
    case "leads":
      page = id ? <LeadDetail key={id} id={id} /> : <Leads />;
      break;
    case "handoffs":
      page = <Handoffs />;
      break;
    case "widget":
      page = <WidgetSettings />;
      break;
    case "knowledge":
      page = <Knowledge />;
      break;
    case "ai":
      page = <AiSettings />;
      break;
    case "account":
      page = <Account />;
      break;
    default:
      page = <Overview />;
  }
  return <Shell current={NAV_KEYS.includes(section) ? section : "overview"}>{page}</Shell>;
}
const NAV_KEYS = ["overview", "conversations", "leads", "handoffs", "widget", "knowledge", "ai", "account"];

function Gate({ config, fetcher }: { config: AppConfig; fetcher?: typeof fetch }) {
  const auth = useAuth();
  if (auth.state.status === "loading") {
    return (
      <main className="center">
        <Loading label="Signing you in…" />
      </main>
    );
  }
  if (auth.state.status === "signed_out") {
    return (
      <main className="center">
        <section className="card">
          <div className="brand dark">
            <span className="brand-mark" aria-hidden="true">
              S
            </span>
            <span>Sales-Agent Admin</span>
          </div>
          <h1>Sign in</h1>
          <p className="muted">Use your company account to manage conversations, leads and your website widget.</p>
          {auth.state.error !== null && (
            <p className="notice bad" role="alert">
              {auth.state.error}
            </p>
          )}
          <button type="button" className="btn primary" onClick={auth.signIn}>
            Sign in
          </button>
        </section>
      </main>
    );
  }
  return (
    <WorkspaceGate config={config} fetcher={fetcher}>
      <Routes />
    </WorkspaceGate>
  );
}

export function ConfigProblems({ problems }: { problems: string[] }) {
  return (
    <main className="center">
      <section className="card" role="alert">
        <h1>Dashboard is not configured</h1>
        <ul>
          {problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
        <p className="muted">Set these in frontend/admin-dashboard/.env (see .env.example) and rebuild.</p>
      </section>
    </main>
  );
}

export function App({ config, client, search, fetcher }: { config: AppConfig; client: OidcClient; search: string; fetcher?: typeof fetch }) {
  return (
    <AuthProvider client={client} search={search}>
      <Gate config={config} fetcher={fetcher} />
    </AuthProvider>
  );
}

export function useConfig(env: Record<string, string | undefined>) {
  return useMemo(() => readConfig(env), [env]);
}
