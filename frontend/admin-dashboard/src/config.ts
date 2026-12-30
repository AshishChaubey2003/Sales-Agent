/** Build-time public configuration. Nothing here is a secret. */
export interface AppConfig {
  oidcIssuer: string;
  oidcClientId: string;
  apiBase: string;
  defaultTenantId: string | null;
  widgetScriptUrl: string;
  widgetApiUrl: string;
}

export const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export type ConfigResult = { ok: true; config: AppConfig } | { ok: false; problems: string[] };

function httpUrl(value: string): boolean {
  try {
    const u = new URL(value);
    return u.protocol === "https:" || u.protocol === "http:";
  } catch {
    return false;
  }
}

export function readConfig(env: Record<string, string | undefined>): ConfigResult {
  const problems: string[] = [];
  const oidcIssuer = (env.VITE_OIDC_ISSUER ?? "").trim().replace(/\/+$/, "");
  const oidcClientId = (env.VITE_OIDC_CLIENT_ID ?? "sales-agent-admin").trim() || "sales-agent-admin";
  const apiBase = ((env.VITE_API_BASE_URL ?? "/api").trim() || "/api").replace(/\/+$/, "");
  const tenant = (env.VITE_TENANT_ID ?? "").trim();
  const widgetScriptUrl = (env.VITE_WIDGET_SCRIPT_URL ?? "").trim();
  const widgetApiUrl = (env.VITE_WIDGET_API_URL ?? "").trim().replace(/\/+$/, "");

  if (!httpUrl(oidcIssuer)) problems.push("VITE_OIDC_ISSUER must be the Keycloak realm URL (http:// or https://)");
  if (!apiBase.startsWith("/") && !httpUrl(apiBase)) problems.push("VITE_API_BASE_URL must be a path like /api or an http(s) URL");
  if (tenant !== "" && !UUID_RE.test(tenant)) problems.push("VITE_TENANT_ID must be a UUID when set");
  if (widgetScriptUrl !== "" && !httpUrl(widgetScriptUrl)) problems.push("VITE_WIDGET_SCRIPT_URL must be an http(s) URL when set");
  if (widgetApiUrl !== "" && !httpUrl(widgetApiUrl)) problems.push("VITE_WIDGET_API_URL must be an http(s) URL when set");
  if (problems.length > 0) return { ok: false, problems };
  return {
    ok: true,
    config: { oidcIssuer, oidcClientId, apiBase, defaultTenantId: tenant === "" ? null : tenant, widgetScriptUrl, widgetApiUrl },
  };
}
