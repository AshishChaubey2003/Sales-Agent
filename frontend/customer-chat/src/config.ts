/** Build-time public configuration. Nothing here is a secret. */
export interface AppConfig {
  apiBaseUrl: string;
  tenantId: string;
  publicKey: string;
  voiceLang: string;
  requestTimeoutMs: number;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export type ConfigResult =
  | { ok: true; config: AppConfig }
  | { ok: false; problems: string[] };

export function readConfig(env: Record<string, string | undefined>): ConfigResult {
  const problems: string[] = [];
  const apiBaseUrl = (env.VITE_API_BASE_URL ?? "").trim().replace(/\/+$/, "");
  const tenantId = (env.VITE_TENANT_ID ?? "").trim();
  const publicKey = (env.VITE_PUBLIC_KEY ?? "").trim();
  if (apiBaseUrl !== "" && !/^https?:\/\//.test(apiBaseUrl)) {
    problems.push("VITE_API_BASE_URL must start with http:// or https://");
  }
  if (!UUID.test(tenantId)) problems.push("VITE_TENANT_ID must be a tenant UUID");
  if (publicKey.length < 32) problems.push("VITE_PUBLIC_KEY is missing or too short");
  const timeout = Number(env.VITE_REQUEST_TIMEOUT_MS ?? "60000");
  const requestTimeoutMs = Number.isFinite(timeout) && timeout >= 1000 ? timeout : 60000;
  if (problems.length > 0) return { ok: false, problems };
  return {
    ok: true,
    config: {
      apiBaseUrl,
      tenantId,
      publicKey,
      voiceLang: (env.VITE_VOICE_LANG ?? "en-US").trim() || "en-US",
      requestTimeoutMs,
    },
  };
}
