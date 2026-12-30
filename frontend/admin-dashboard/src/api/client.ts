import type {
  Conversation,
  ConversationDetail,
  Handoff,
  Lead,
  Page,
  Stats,
  TenantSettings,
  TenantSettingsPatch,
  WidgetKey,
  WidgetUpdate,
} from "./types";

export type ErrorKind =
  | "unauthenticated" // 401: sign in again
  | "forbidden" // 403: role lacks the permission (or no access to this workspace)
  | "not_found"
  | "conflict" // 409
  | "invalid" // 422
  | "rate_limited" // 429
  | "unavailable" // 5xx
  | "network"
  | "malformed";

export class ApiError extends Error {
  constructor(
    readonly kind: ErrorKind,
    readonly status: number,
    readonly detail: string | null = null,
    readonly retryAfterSeconds: number | null = null,
  ) {
    super(kind); // the message is a fixed word: never raw server text or tokens
  }
}

export type Fetcher = typeof fetch;

export interface ApiDeps {
  baseUrl: string;
  tenantId: string;
  /** Returns a fresh access token, or null when signed out. `force` bypasses the cache (after a 401). */
  getToken: (force: boolean) => Promise<string | null>;
  onSignedOut: () => void;
  fetcher?: Fetcher;
  timeoutMs?: number;
}

function kindFor(status: number): ErrorKind {
  if (status === 401) return "unauthenticated";
  if (status === 403) return "forbidden";
  if (status === 404) return "not_found";
  if (status === 409) return "conflict";
  if (status === 422) return "invalid";
  if (status === 429) return "rate_limited";
  return status >= 500 ? "unavailable" : "malformed";
}

/** Only short, known-safe codes or messages from the server are surfaced. */
function safeDetail(body: unknown): string | null {
  if (typeof body !== "object" || body === null) return null;
  const d = (body as { detail?: unknown }).detail;
  if (typeof d === "string") return d.slice(0, 160);
  if (typeof d === "object" && d !== null) {
    const m = (d as { message?: unknown }).message;
    if (typeof m === "string") return m.slice(0, 160);
  }
  return null;
}

function obj(v: unknown): Record<string, unknown> {
  if (typeof v !== "object" || v === null || Array.isArray(v)) throw new ApiError("malformed", 200);
  return v as Record<string, unknown>;
}
function list(v: unknown, key = "items"): unknown[] {
  const a = obj(v)[key];
  if (!Array.isArray(a)) throw new ApiError("malformed", 200);
  return a;
}

export class AdminApi {
  private readonly f: Fetcher;
  constructor(private readonly d: ApiDeps) {
    this.f = d.fetcher ?? ((...a) => fetch(...a));
  }

  private tenantPath(path: string): string {
    return `${this.d.baseUrl}/tenants/${encodeURIComponent(this.d.tenantId)}${path}`;
  }

  private async send(path: string, init: { method?: string; body?: unknown; signal?: AbortSignal } = {}, retried = false): Promise<unknown> {
    const token = await this.d.getToken(retried);
    if (token === null) {
      this.d.onSignedOut();
      throw new ApiError("unauthenticated", 401);
    }
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), this.d.timeoutMs ?? 30_000);
    init.signal?.addEventListener("abort", () => ctl.abort(), { once: true });
    let res: Response;
    try {
      res = await this.f(this.tenantPath(path), {
        method: init.method ?? "GET",
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "application/json",
          ...(init.body !== undefined ? { "Content-Type": "application/json" } : {}),
        },
        body: init.body === undefined ? undefined : JSON.stringify(init.body),
        credentials: "omit",
        cache: "no-store",
        signal: ctl.signal,
      });
    } catch {
      throw new ApiError("network", 0);
    } finally {
      clearTimeout(timer);
    }
    if (res.status === 401 && !retried) return this.send(path, init, true);
    let body: unknown = null;
    try {
      body = await res.json();
    } catch {
      /* empty or non-JSON body */
    }
    if (!res.ok) {
      if (res.status === 401) this.d.onSignedOut();
      const retry = Number(res.headers.get("Retry-After"));
      throw new ApiError(kindFor(res.status), res.status, safeDetail(body), Number.isFinite(retry) && retry > 0 ? retry : null);
    }
    if (body === null) throw new ApiError("malformed", res.status);
    return body;
  }

  async stats(signal?: AbortSignal): Promise<Stats> {
    const o = obj(await this.send("/stats", { signal }));
    const n = (k: string): number => {
      const v = o[k];
      if (typeof v !== "number") throw new ApiError("malformed", 200);
      return v;
    };
    return {
      conversations_total: n("conversations_total"),
      conversations_active: n("conversations_active"),
      conversations_handed_off: n("conversations_handed_off"),
      conversations_last_7_days: n("conversations_last_7_days"),
      messages_total: n("messages_total"),
      leads_total: n("leads_total"),
      leads_last_7_days: n("leads_last_7_days"),
      handoffs_open: n("handoffs_open"),
    };
  }

  private page<T>(raw: unknown): Page<T> {
    const o = obj(raw);
    return { items: list(raw) as T[], limit: Number(o.limit ?? 0), offset: Number(o.offset ?? 0) };
  }

  async conversations(q: { status?: string; limit?: number; offset?: number } = {}, signal?: AbortSignal): Promise<Page<Conversation>> {
    const p = new URLSearchParams();
    if (q.status) p.set("status", q.status);
    p.set("limit", String(q.limit ?? 50));
    p.set("offset", String(q.offset ?? 0));
    return this.page<Conversation>(await this.send(`/conversations?${p}`, { signal }));
  }

  async conversation(id: string, q: { beforeSeq?: number; limit?: number } = {}, signal?: AbortSignal): Promise<ConversationDetail> {
    const p = new URLSearchParams({ limit: String(q.limit ?? 100) });
    if (q.beforeSeq !== undefined) p.set("before_seq", String(q.beforeSeq));
    const o = obj(await this.send(`/conversations/${encodeURIComponent(id)}?${p}`, { signal }));
    return {
      conversation: obj(o.conversation) as unknown as Conversation,
      messages: list(o, "messages") as ConversationDetail["messages"],
      redacted: o.redacted === true,
    };
  }

  async leads(q: { limit?: number; offset?: number } = {}, signal?: AbortSignal): Promise<Page<Lead>> {
    const p = new URLSearchParams({ limit: String(q.limit ?? 50), offset: String(q.offset ?? 0) });
    return this.page<Lead>(await this.send(`/leads?${p}`, { signal }));
  }

  /** Full contact details. Needs leads.manage and is recorded in the audit log by the server. */
  async revealLead(id: string): Promise<Lead> {
    return obj(await this.send(`/leads/${encodeURIComponent(id)}`)) as unknown as Lead;
  }

  async handoffs(q: { status?: string; limit?: number; offset?: number } = {}, signal?: AbortSignal): Promise<Page<Handoff>> {
    const p = new URLSearchParams({ limit: String(q.limit ?? 50), offset: String(q.offset ?? 0) });
    if (q.status) p.set("status", q.status);
    return this.page<Handoff>(await this.send(`/handoffs?${p}`, { signal }));
  }

  async acknowledgeHandoff(id: string): Promise<Handoff> {
    return obj(await this.send(`/handoffs/${encodeURIComponent(id)}/acknowledge`, { method: "POST" })) as unknown as Handoff;
  }

  async resolveHandoff(id: string): Promise<Handoff> {
    return obj(await this.send(`/handoffs/${encodeURIComponent(id)}/resolve`, { method: "POST" })) as unknown as Handoff;
  }

  async widget(signal?: AbortSignal): Promise<WidgetKey> {
    const o = obj(await this.send("/widget", { signal }));
    return {
      configured: o.configured === true,
      public_key: typeof o.public_key === "string" ? o.public_key : null,
      allowed_origins: Array.isArray(o.allowed_origins) ? o.allowed_origins.filter((x): x is string => typeof x === "string") : [],
      enabled: o.enabled === true,
    };
  }

  async updateWidget(body: WidgetUpdate): Promise<WidgetKey> {
    const o = obj(await this.send("/widget", { method: "PUT", body }));
    return {
      configured: o.configured === true,
      public_key: typeof o.public_key === "string" ? o.public_key : null,
      allowed_origins: Array.isArray(o.allowed_origins) ? o.allowed_origins.filter((x): x is string => typeof x === "string") : [],
      enabled: o.enabled === true,
    };
  }

  async settings(signal?: AbortSignal): Promise<TenantSettings> {
    return obj(await this.send("/settings", { signal })) as unknown as TenantSettings;
  }

  async updateSettings(patch: TenantSettingsPatch): Promise<TenantSettings> {
    return obj(await this.send("/settings", { method: "PATCH", body: patch })) as unknown as TenantSettings;
  }
}
