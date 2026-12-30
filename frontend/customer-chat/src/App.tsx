import { useMemo } from "react";
import type { ChatApi } from "./api/client";
import { ChatPanel } from "./components/ChatPanel";
import { readConfig, type AppConfig } from "./config";

export function ConfigProblems({ problems }: { problems: string[] }) {
  return (
    <main className="chat-root theme-auto standalone">
      <h1 className="title">Chat is not configured</h1>
      <ul>
        {problems.map((p) => (
          <li key={p}>{p}</li>
        ))}
      </ul>
      <p>Copy .env.example to .env.local and set the public values.</p>
    </main>
  );
}

export function App({ config, api }: { config: AppConfig; api?: ChatApi }) {
  return (
    <main className="chat-root theme-auto standalone">
      <ChatPanel config={config} api={api} standalone />
    </main>
  );
}

export function Root() {
  const result = useMemo(() => readConfig(import.meta.env as Record<string, string | undefined>), []);
  if (!result.ok) return <ConfigProblems problems={result.problems} />;
  return <App config={result.config} />;
}
