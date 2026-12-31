import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App, ConfigProblems } from "./App";
import { OidcClient, browserDeps } from "./auth/oidc";
import { readConfig } from "./config";
import "./styles.css";

const root = createRoot(document.getElementById("root") as HTMLElement);
const cfg = readConfig(import.meta.env as unknown as Record<string, string | undefined>);

if (!cfg.ok) {
  root.render(<ConfigProblems problems={cfg.problems} />);
} else {
  const client = new OidcClient({ issuer: cfg.config.oidcIssuer, clientId: cfg.config.oidcClientId, redirectUri: `${window.location.origin}${import.meta.env.BASE_URL}` }, browserDeps());
  root.render(
    <StrictMode>
      <App config={cfg.config} client={client} search={window.location.search} />
    </StrictMode>,
  );
}
