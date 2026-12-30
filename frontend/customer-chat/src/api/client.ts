import type { AppConfig } from "../config";

/** Why a call failed, in terms the UI can act on. */
export type ErrorKind =
  | "network" // fetch itself failed: offline, DNS, CORS, server down
  | "timeout"
  | "session_expired" // 401: visitor token missing, forged or expired
  | "access_denied" // 403: key/origin/tenant refused, or key disabled
  | "not_found"
  | "rate_limited"
  | "busy" // 409 turn_in_progress: another turn is running
  | "conversation_closed"
  | "conflict" // other 409s
  | "invalid" // 422
  | "not_configured" // 503 brain_not_configured or widget API off
  | "unavailable" // 5xx: backend or the AI provider is failing
  | "bad_response"; // 2xx with a body we cannot trust

export class ApiError extends Error {
  readonly kind: ErrorKind;
  readonly status: number | null;
  readonly retryAfterSeconds: number | null;

  constructor(kind: ErrorKind, status: number | null = null, retryAfter: number | null = null) {
    super(kind);
    this.name = "ApiError";
    this.kind = kind;
    this.status = status;
    this.retryAfterSeconds = retryAfter;
  }
}

export interface PublicMessage {
  seq: number;
  role: "customer" | "assistant" | string;
  content: string;
}

export interface PublicConversation {
  id: string;
  status: "active" | "closed" | "handed_off" | string;
  stage: string;
  messageCount: number;
  messages: PublicMessage[];
}

export interface SendResult {
  customerSeq: number;
  assistantSeq: number;
  reply: string;
  stage: string;
  replayed: boolean;
}

export interface VisitorSession {
  token: string;
  expiresInSeconds: number;
}

type Json = Record<string, unknown>;

function isObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function str(value: unknown): string {
  if (typeof value !== "string") throw new ApiError("bad_response");
  return value;
}

function int(value: unknown): number {
  if (typeof value !== "number" || !Number.isInteger(value)) throw new ApiError("bad_response");
  return value;
}

export function parseConversation(raw: unknown): PublicConversation {
  if (!isObject(raw)) throw new ApiError("bad_response");
  const messages = raw.messages ?? [];
  if (!Array.isArray(messages)) throw new ApiError("bad_response");
  return {
    id: str(raw.id),
    status: str(raw.status),
    stage: str(raw.stage),
    messageCount: int(raw.message_count),
    messages: messages.map((m) => {
      if (!isObject(m)) throw new ApiError("bad_response");
      return { seq: int(m.seq), role: str(m.role), content: str(m.content) };
    }),
  };
}

export function parseSend(raw: unknown): SendResult {
  if (!isObject(raw)) throw new ApiError("bad_response");
  const reply = str(raw.reply);
  if (reply.trim() === "") throw new ApiError("bad_response");
  if (typeof raw.replayed !== "boolean") throw new ApiError("bad_response");
  return {
    customerSeq: int(raw.customer_seq),
    assistantSeq: int(raw.assistant_seq),
    reply,
    stage: str(raw.stage),
    replayed: raw.replayed,
  };
}

export function parseSession(raw: unknown): VisitorSession {
  if (!isObject(raw)) throw new ApiError("bad_response");
  const token = str(raw.token);
  if (token === "") throw new ApiError("bad_response");
  return { token, expiresInSeconds: int(raw.expires_in) };
}

function errorCode(body: unknown): string | null {
  if (isObject(body) && isObject(body.detail) && typeof body.detail.code === "string") {
    return body.detail.code;
  }
  return null;
}

function retryAfter(response: Response): number | null {
  const raw = response.headers.get("Retry-After");
  const n = raw === null ? NaN : Number.parseInt(raw, 10);
  return Number.isFinite(n) && n > 0 ? n : null;
}

export function classify(status: number, body: unknown, response: Response): ApiError {
  const wait = retryAfter(response);
  const code = errorCode(body);
  if (status === 401) return new ApiError("session_expired", status);
  if (status === 403) return new ApiError("access_denied", status);
  if (status === 404) return new ApiError("not_found", status);
  if (status === 429) return new ApiError("rate_limited", status, wait);
  if (status === 409) {
    if (code === "turn_in_progress") return new ApiError("busy", status, wait);
    if (code === "conversation_closed" || code === "invalid_transition") {
      return new ApiError("conversation_closed", status);
    }
    return new ApiError("conflict", status);
  }
  if (status === 422 || status === 400) return new ApiError("invalid", status);
  if (status === 503) return new ApiError("not_configured", status, wait);
  return new ApiError("unavailable", status, wait);
}

export type Fetcher = typeof fetch;

/** Thin typed wrapper over the existing /public/v1 visitor API. No retries here:
 * retrying a send is the caller's decision (it must reuse the same client_message_id). */
export class ChatApi {
  private token: string | null = null;

  constructor(
    private readonly config: AppConfig,
    private readonly fetcher: Fetcher = (...args) => fetch(...args),
  ) {}

  hasToken(): boolean {
    return this.token !== null;
  }

  clearToken(): void {
    this.token = null;
  }

  private async call(path: string, init: RequestInit & { auth: boolean }): Promise<unknown> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.config.requestTimeoutMs);
    const headers: Record<string, string> = { Accept: "application/json" };
    if (init.body !== undefined) headers["Content-Type"] = "application/json";
    if (init.auth) {
      if (this.token === null) throw new ApiError("session_expired");
      headers.Authorization = `Bearer ${this.token}`;
    }
    let response: Response;
    try {
      response = await this.fetcher(`${this.config.apiBaseUrl}/public/v1${path}`, {
        method: init.method,
        body: init.body,
        headers,
        signal: controller.signal,
        credentials: "omit",
        cache: "no-store",
        referrerPolicy: "no-referrer",
      });
    } catch (error) {
      if (controller.signal.aborted) throw new ApiError("timeout");
      void error;
      throw new ApiError("network");
    } finally {
      clearTimeout(timer);
    }
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) throw classify(response.status, body, response);
    if (body === null) throw new ApiError("bad_response", response.status);
    return body;
  }

  /** The public key and tenant id identify the tenant; the backend re-checks both
   * plus the browser Origin. Nothing here grants access by itself. */
  async startSession(): Promise<VisitorSession> {
    const raw = await this.call("/sessions", {
      auth: false,
      method: "POST",
      body: JSON.stringify({
        tenant_id: this.config.tenantId,
        public_key: this.config.publicKey,
      }),
    });
    const session = parseSession(raw);
    this.token = session.token; // memory only: never localStorage/sessionStorage
    return session;
  }

  async createConversation(): Promise<PublicConversation> {
    return parseConversation(await this.call("/conversations", { auth: true, method: "POST" }));
  }

  async getConversation(id: string): Promise<PublicConversation> {
    return parseConversation(
      await this.call(`/conversations/${encodeURIComponent(id)}`, { auth: true, method: "GET" }),
    );
  }

  async sendMessage(id: string, clientMessageId: string, content: string): Promise<SendResult> {
    return parseSend(
      await this.call(`/conversations/${encodeURIComponent(id)}/messages`, {
        auth: true,
        method: "POST",
        body: JSON.stringify({ client_message_id: clientMessageId, content }),
      }),
    );
  }

  async requestHandoff(id: string): Promise<PublicConversation> {
    return parseConversation(
      await this.call(`/conversations/${encodeURIComponent(id)}/handoff`, {
        auth: true,
        method: "POST",
      }),
    );
  }

  async closeConversation(id: string): Promise<PublicConversation> {
    return parseConversation(
      await this.call(`/conversations/${encodeURIComponent(id)}/close`, {
        auth: true,
        method: "POST",
      }),
    );
  }
}
