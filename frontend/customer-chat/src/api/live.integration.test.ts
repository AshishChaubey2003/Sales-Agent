/**
 * Opt-in contract test against a REAL running backend (npm run test:integration).
 * Skipped unless LIVE_API_BASE_URL, LIVE_TENANT_ID, LIVE_PUBLIC_KEY and LIVE_ORIGIN are set.
 * LIVE_ORIGIN must be in the tenant's widget allowed origins (Node sends no Origin of its
 * own, so this test adds it the way a browser would).
 * It proves the HTTP contract (auth, tenancy, history, handoff). Whether the reply comes from
 * a real model depends on the backend; it is NOT asserted here.
 */
import { describe, expect, it } from "vitest";
import { ApiError, ChatApi } from "./client";
import type { AppConfig } from "../config";

const env = process.env;
const live = env.LIVE_API_BASE_URL && env.LIVE_TENANT_ID && env.LIVE_PUBLIC_KEY && env.LIVE_ORIGIN;

function config(over: Partial<AppConfig> = {}): AppConfig {
  return {
    apiBaseUrl: env.LIVE_API_BASE_URL ?? "",
    tenantId: env.LIVE_TENANT_ID ?? "",
    publicKey: env.LIVE_PUBLIC_KEY ?? "",
    voiceLang: "en-US",
    requestTimeoutMs: 60_000,
    ...over,
  };
}
const withOrigin = (origin: string): typeof fetch => (input, init) =>
  fetch(input, { ...init, headers: { ...(init?.headers as Record<string, string>), Origin: origin } });

describe.skipIf(!live)("live backend contract", () => {
  const origin = env.LIVE_ORIGIN ?? "";

  it("visitor session -> conversation -> message -> history -> handoff", async () => {
    const api = new ChatApi(config(), withOrigin(origin));
    const session = await api.startSession();
    expect(session.expiresInSeconds).toBeGreaterThan(0);
    const created = await api.createConversation();
    expect(created.status).toBe("active");
    const result = await api.sendMessage(created.id, crypto.randomUUID(), "Hello, what do you sell?");
    expect(result.reply.length).toBeGreaterThan(0);
    const history = await api.getConversation(created.id);
    expect(history.messages.map((m) => m.role)).toEqual(["customer", "assistant"]);
    expect(history.messages[1]?.content).toBe(result.reply);
    const handed = await api.requestHandoff(created.id);
    expect(handed.status).toBe("handed_off");
  });

  it("replays instead of duplicating when the same client_message_id is resent", async () => {
    const api = new ChatApi(config(), withOrigin(origin));
    await api.startSession();
    const c = await api.createConversation();
    const id = crypto.randomUUID();
    const first = await api.sendMessage(c.id, id, "Same message");
    const again = await api.sendMessage(c.id, id, "Same message");
    expect(again.replayed).toBe(true);
    expect(again.reply).toBe(first.reply);
    expect((await api.getConversation(c.id)).messages).toHaveLength(2);
  });

  it("refuses a wrong public key, a wrong tenant and a foreign origin with the same 403", async () => {
    const attempts = [
      new ChatApi(config({ publicKey: "x".repeat(43) }), withOrigin(origin)),
      new ChatApi(config({ tenantId: crypto.randomUUID() }), withOrigin(origin)),
      new ChatApi(config(), withOrigin("https://evil.example.com")),
    ];
    for (const api of attempts) {
      await expect(api.startSession()).rejects.toMatchObject({ kind: "access_denied", status: 403 });
    }
  });

  it("rejects a forged token and keeps conversations private to their visitor", async () => {
    const owner = new ChatApi(config(), withOrigin(origin));
    await owner.startSession();
    const c = await owner.createConversation();
    const other = new ChatApi(config(), withOrigin(origin));
    await other.startSession();
    await expect(other.getConversation(c.id)).rejects.toMatchObject({ kind: "not_found" });
    const forged = new ChatApi(config(), async (input, init) =>
      fetch(input, { ...init, headers: { ...(init?.headers as Record<string, string>), Origin: origin, Authorization: "Bearer forged.token" } }),
    );
    await forged.startSession().catch(() => undefined);
    const raw = await fetch(`${env.LIVE_API_BASE_URL}/public/v1/conversations`, {
      method: "POST",
      headers: { Authorization: "Bearer forged.token", Origin: origin },
    });
    expect(raw.status).toBe(401);
    expect(new ApiError("session_expired").kind).toBe("session_expired");
  });
});
