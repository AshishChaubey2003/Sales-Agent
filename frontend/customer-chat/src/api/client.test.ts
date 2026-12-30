import { describe, expect, it } from "vitest";
import { ApiError } from "./client";
import { CONFIG, baseRoutes, conversation, json, makeApi, sent } from "../test/helpers";

describe("ChatApi", () => {
  it("creates a visitor session with tenant id + public key, then uses the bearer token", async () => {
    const { api, calls } = makeApi({
      ...baseRoutes(),
      "GET /conversations/:id": () => json(200, conversation({ messages: [{ seq: 1, role: "customer", content: "hi" }] })),
    });
    await api.startSession();
    expect(calls[0]).toMatchObject({ method: "POST", path: "/sessions", body: { tenant_id: CONFIG.tenantId, public_key: CONFIG.publicKey } });
    expect(calls[0]?.headers.Authorization).toBeUndefined();
    const created = await api.createConversation();
    expect(calls[1]?.headers.Authorization).toBe("Bearer visitor-token-abc");
    const history = await api.getConversation(created.id);
    expect(history.messages).toEqual([{ seq: 1, role: "customer", content: "hi" }]);
  });

  it("refuses to call authorised routes without a token", async () => {
    const { api, calls } = makeApi(baseRoutes());
    await expect(api.createConversation()).rejects.toMatchObject({ kind: "session_expired" });
    expect(calls).toHaveLength(0);
  });

  it.each([
    [401, { detail: "Not authenticated" }, "session_expired"],
    [403, { detail: "Access denied" }, "access_denied"],
    [404, { detail: { code: "not_found", message: "x" } }, "not_found"],
    [409, { detail: { code: "turn_in_progress", message: "x" } }, "busy"],
    [409, { detail: { code: "conversation_closed", message: "x" } }, "conversation_closed"],
    [409, { detail: { code: "idempotency_mismatch", message: "x" } }, "conflict"],
    [422, { detail: "bad" }, "invalid"],
    [503, { detail: { code: "brain_not_configured", message: "x" } }, "not_configured"],
    [500, { detail: "boom" }, "unavailable"],
    [502, "<html>", "unavailable"],
  ])("maps HTTP %i to %s", async (status, body, kind) => {
    const { api } = makeApi({ ...baseRoutes(), "POST /conversations/:id/messages": () => json(status as number, body) });
    await api.startSession();
    await expect(api.sendMessage("c0000000-0000-4000-8000-000000000001", "m", "hi")).rejects.toMatchObject({ kind });
  });

  it("reads Retry-After on 429", async () => {
    const { api } = makeApi({ ...baseRoutes(), "POST /conversations/:id/messages": () => json(429, { detail: "Too many requests" }, { "Retry-After": "7" }) });
    await api.startSession();
    await expect(api.sendMessage("c0000000-0000-4000-8000-000000000001", "m", "hi")).rejects.toMatchObject({ kind: "rate_limited", retryAfterSeconds: 7 });
  });

  it("reports network failures and timeouts distinctly", async () => {
    const down = makeApi({ "POST /sessions": () => new TypeError("failed to fetch") });
    await expect(down.api.startSession()).rejects.toMatchObject({ kind: "network" });
  });

  it.each([
    ["not an object", json(200, [])],
    ["missing reply", json(200, { customer_seq: 1, assistant_seq: 2, stage: "x", replayed: false })],
    ["blank reply", json(200, sent("   "))],
    ["wrong types", json(200, sent("ok", { assistant_seq: "2" }))],
  ])("rejects a malformed send response (%s)", async (_name, response) => {
    const { api } = makeApi({ ...baseRoutes(), "POST /conversations/:id/messages": () => response.clone() });
    await api.startSession();
    await expect(api.sendMessage("c0000000-0000-4000-8000-000000000001", "m", "hi")).rejects.toBeInstanceOf(ApiError);
  });

  it("rejects an empty or malformed session response", async () => {
    for (const body of [{}, { token: "", expires_in: 5 }, { token: "t", expires_in: "5" }]) {
      const { api } = makeApi({ "POST /sessions": () => json(201, body) });
      await expect(api.startSession()).rejects.toMatchObject({ kind: "bad_response" });
    }
  });

  it("never persists the token in browser storage", async () => {
    const { api } = makeApi(baseRoutes());
    await api.startSession();
    expect(JSON.stringify({ ...localStorage })).not.toContain("visitor-token");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("visitor-token");
    expect(document.cookie).toBe("");
  });
});
