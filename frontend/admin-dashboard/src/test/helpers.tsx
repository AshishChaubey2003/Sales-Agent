import { render } from "@testing-library/react";
import { App } from "../App";
import type { OidcClient } from "../auth/oidc";
import { readConfig } from "../config";

export const TENANT = "11111111-1111-4111-8111-111111111111";
export const CONV = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
export const CONV2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
export const LEAD = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
export const HO = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";

export type Handler = (url: URL, init: RequestInit) => { status?: number; body?: unknown; headers?: Record<string, string> } | undefined;

export interface Call {
  method: string;
  path: string;
  search: string;
  headers: Record<string, string>;
  body: unknown;
}

/** Fake fetch routed by "METHOD /path-after-tenant". Records every call. */
export function fakeApi(routes: Record<string, Handler["length"] extends never ? never : (url: URL, call: Call) => { status?: number; body?: unknown; headers?: Record<string, string> }>) {
  const calls: Call[] = [];
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://x.test");
    const headers = (init.headers ?? {}) as Record<string, string>;
    const call: Call = {
      method: init.method ?? "GET",
      path: url.pathname.replace(`/api/tenants/${TENANT}`, ""),
      search: url.search,
      headers,
      body: typeof init.body === "string" ? JSON.parse(init.body) : undefined,
    };
    calls.push(call);
    const h = routes[`${call.method} ${call.path}`];
    const r = h ? h(url, call) : { status: 404, body: { detail: "nope" } };
    return new Response(JSON.stringify(r.body ?? {}), { status: r.status ?? 200, headers: { "Content-Type": "application/json", ...(r.headers ?? {}) } });
  }) as typeof fetch;
  return { fetcher, calls };
}

export function fakeClient(opts: { signedIn?: boolean } = {}) {
  const signedIn = opts.signedIn ?? true;
  const idToken = `x.${btoa(JSON.stringify({ name: "Asha Admin", email: "asha@example.com", preferred_username: "asha" }))}.y`;
  const c = {
    completeLogin: async () => (signedIn ? { accessToken: "tok", refreshToken: null, idToken, expiresAt: Date.now() + 3_600_000 } : null),
    beginLogin: async () => undefined,
    accessToken: async () => "tok",
    logout: async () => undefined,
  };
  return c as unknown as OidcClient;
}

export function mount(routes: Parameters<typeof fakeApi>[0], hash = "#/overview", opts: { signedIn?: boolean; tenant?: string | null } = {}) {
  localStorage.clear();
  if (opts.tenant !== null) localStorage.setItem("sa.admin.tenant", opts.tenant ?? TENANT);
  window.location.hash = hash;
  const cfg = readConfig({ VITE_OIDC_ISSUER: "https://idp.example/realms/sales-agent", VITE_API_BASE_URL: "/api" });
  if (!cfg.ok) throw new Error("bad test config");
  const api = fakeApi(routes);
  const view = render(<App config={cfg.config} client={fakeClient(opts)} search="" fetcher={api.fetcher} />);
  return { ...view, ...api };
}

export const stats = {
  conversations_total: 42,
  conversations_active: 7,
  conversations_handed_off: 3,
  conversations_last_7_days: 12,
  messages_total: 380,
  leads_total: 9,
  leads_last_7_days: 4,
  handoffs_open: 2,
};

export function conv(id: string, over: Record<string, unknown> = {}) {
  return { id, channel: "widget", status: "active", stage: "discovery", message_count: 4, started_at: new Date().toISOString(), last_activity_at: new Date().toISOString(), ended_at: null, created_by_me: false, ...over };
}
export const lead = { id: LEAD, conversation_id: CONV, status: "new", qualification_status: "unqualified", created_at: "2026-12-30T10:00:00Z", anonymized: false, name: "A*** K***", email: "a***@example.com", phone: "+91*****210" };
export const handoff = { id: HO, conversation_id: CONV, reason: "Visitor asked for a person", status: "open", created_at: "2026-12-30T11:00:00Z", acknowledged_at: null, resolved_at: null };
export const page = <T,>(items: T[]) => ({ items, limit: 50, offset: 0 });
