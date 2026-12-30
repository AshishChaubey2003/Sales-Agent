import { describe, expect, it, vi } from "vitest";
import { AdminApi, ApiError } from "./client";

function make(responses: Response[], getToken = vi.fn(async (...a: [boolean]): Promise<string | null> => (a.length ? "tok" : "tok"))) {
  const calls: { url: string; init: RequestInit }[] = [];
  const out = [...responses];
  const fetcher = (async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    const r = out.shift();
    if (!r) throw new TypeError("offline");
    return r;
  }) as unknown as typeof fetch;
  const onSignedOut = vi.fn();
  const api = new AdminApi({ baseUrl: "/api", tenantId: "t-1", getToken, onSignedOut, fetcher });
  return { api, calls, onSignedOut, getToken };
}
const json = (b: unknown, status = 200, headers: Record<string, string> = {}) => new Response(JSON.stringify(b), { status, headers });

describe("AdminApi", () => {
  it("sends a bearer token, the tenant in the path, and omits cookies", async () => {
    const { api, calls } = make([json({ items: [], limit: 50, offset: 0 })]);
    await api.conversations({ status: "active", limit: 10, offset: 20 });
    expect(calls[0]?.url).toBe("/api/tenants/t-1/conversations?status=active&limit=10&offset=20");
    expect((calls[0]?.init.headers as Record<string, string>).Authorization).toBe("Bearer tok");
    expect(calls[0]?.init.credentials).toBe("omit");
  });

  it("retries once with a forced refresh after a 401", async () => {
    const { api, getToken } = make([json({}, 401), json({ conversations_total: 1, conversations_active: 0, conversations_handed_off: 0, conversations_last_7_days: 0, messages_total: 0, leads_total: 0, leads_last_7_days: 0, handoffs_open: 0 })]);
    await api.stats();
    expect(getToken).toHaveBeenNthCalledWith(1, false);
    expect(getToken).toHaveBeenNthCalledWith(2, true);
  });

  it("signs out when the second attempt is also 401", async () => {
    const { api, onSignedOut } = make([json({}, 401), json({}, 401)]);
    await expect(api.stats()).rejects.toMatchObject({ kind: "unauthenticated" });
    expect(onSignedOut).toHaveBeenCalled();
  });

  it("signs out without calling the API when there is no token", async () => {
    const { api, calls, onSignedOut } = make([], vi.fn(async (...a: [boolean]): Promise<string | null> => (a.length ? null : null)));
    await expect(api.stats()).rejects.toMatchObject({ kind: "unauthenticated" });
    expect(calls).toHaveLength(0);
    expect(onSignedOut).toHaveBeenCalled();
  });

  it.each([
    [403, "forbidden"],
    [404, "not_found"],
    [409, "conflict"],
    [422, "invalid"],
    [429, "rate_limited"],
    [503, "unavailable"],
  ])("maps HTTP %i to %s", async (status, kind) => {
    const { api } = make([json({ detail: "x" }, status)]);
    await expect(api.stats()).rejects.toMatchObject({ kind });
  });

  it("reads Retry-After and reports network failures and malformed bodies", async () => {
    const a = make([json({}, 429, { "Retry-After": "7" })]);
    await expect(a.api.stats()).rejects.toMatchObject({ retryAfterSeconds: 7 });
    const b = make([]);
    await expect(b.api.stats()).rejects.toMatchObject({ kind: "network" });
    const c = make([json({ items: "nope" })]);
    await expect(c.api.leads()).rejects.toBeInstanceOf(ApiError);
  });

  it("encodes the tenant id and sends JSON for writes", async () => {
    const calls: string[] = [];
    const fetcher = (async (u: string, init: RequestInit) => {
      calls.push(`${init.method} ${u} ${String(init.body)}`);
      return json({ configured: true, public_key: "k", allowed_origins: [], enabled: true });
    }) as unknown as typeof fetch;
    const api = new AdminApi({ baseUrl: "/api", tenantId: "a/b", getToken: async () => "t", onSignedOut: () => undefined, fetcher });
    await api.updateWidget({ enabled: false });
    expect(calls[0]).toBe('PUT /api/tenants/a%2Fb/widget {"enabled":false}');
  });
});
