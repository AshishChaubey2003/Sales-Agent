import { ChatApi, type Fetcher } from "../api/client";
import type { AppConfig } from "../config";

export const CONFIG: AppConfig = {
  apiBaseUrl: "http://api.test",
  tenantId: "11111111-1111-4111-8111-111111111111",
  publicKey: "k".repeat(43),
  voiceLang: "en-US",
  requestTimeoutMs: 5000,
};

export interface Call {
  method: string;
  path: string;
  headers: Record<string, string>;
  body: unknown;
}

type Handler = (call: Call) => Response | Promise<Response> | Error;

export function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

export const conversation = (over: Record<string, unknown> = {}) => ({
  id: "c0000000-0000-4000-8000-000000000001",
  status: "active",
  stage: "greeting",
  message_count: 0,
  messages: [],
  ...over,
});

export const sent = (reply: string, over: Record<string, unknown> = {}) => ({
  customer_seq: 1,
  assistant_seq: 2,
  reply,
  stage: "greeting",
  replayed: false,
  ...over,
});

/** A scripted stand-in for the HTTP layer (a test double of the backend contract,
 * not an AI): routes are matched by "METHOD path". */
export function makeApi(routes: Record<string, Handler | Handler[]>) {
  const calls: Call[] = [];
  const fetcher: Fetcher = async (input, init) => {
    const url = new URL(String(input));
    const path = url.pathname.replace("/public/v1", "");
    const call: Call = {
      method: init?.method ?? "GET",
      path,
      headers: (init?.headers ?? {}) as Record<string, string>,
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
    };
    calls.push(call);
    const key = `${call.method} ${path.replace(/c0000000-[0-9a-f-]+/, ":id")}`;
    const entry = routes[key];
    if (entry === undefined) return json(404, { detail: "Not found" });
    const handler = Array.isArray(entry) ? (entry.length > 1 ? entry.shift()! : entry[0]!) : entry;
    const out = await handler(call);
    if (out instanceof Error) throw out;
    return out;
  };
  return { api: new ChatApi(CONFIG, fetcher), calls };
}

export const okSession = () => json(201, { token: "visitor-token-abc", expires_in: 1800 });
export const okConversation = () => json(201, conversation());
export const baseRoutes = (): Record<string, Handler | Handler[]> => ({
  "POST /sessions": okSession,
  "POST /conversations": okConversation,
});
