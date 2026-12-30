import { describe, expect, it, vi } from "vitest";
import { decodeClaims, OidcClient, OidcError, type OidcDeps } from "./oidc";

const ISS = "https://idp.example/realms/r";
function setup(handler?: (url: string, init?: RequestInit) => Response) {
  const store = new Map<string, string>();
  let now = 1_000_000;
  const navigated: string[] = [];
  const replaced: string[] = [];
  const requests: { url: string; body: string }[] = [];
  const fetchFn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    requests.push({ url, body: String(init?.body ?? "") });
    if (url.endsWith("/.well-known/openid-configuration"))
      return new Response(JSON.stringify({ authorization_endpoint: `${ISS}/auth`, token_endpoint: `${ISS}/token`, end_session_endpoint: `${ISS}/logout` }));
    if (handler) return handler(url, init);
    return new Response(JSON.stringify({ access_token: "AT", refresh_token: "RT", id_token: "IT", expires_in: 300 }));
  });
  const deps: OidcDeps = {
    fetch: fetchFn as unknown as typeof fetch,
    storage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => void store.set(k, v), removeItem: (k) => void store.delete(k) },
    navigate: (u) => void navigated.push(u),
    now: () => now,
    crypto: globalThis.crypto,
    replaceUrl: (u) => void replaced.push(u),
  };
  const client = new OidcClient({ issuer: ISS, clientId: "sales-agent-admin", redirectUri: "http://localhost:5173/" }, deps);
  return { client, store, navigated, replaced, requests, advance: (ms: number) => (now += ms) };
}

async function login(s: ReturnType<typeof setup>) {
  await s.client.beginLogin();
  const u = new URL(s.navigated[0] as string);
  return { u, state: u.searchParams.get("state") as string };
}

describe("OidcClient", () => {
  it("starts login with PKCE S256 and no secret", async () => {
    const s = setup();
    const { u } = await login(s);
    expect(u.searchParams.get("code_challenge_method")).toBe("S256");
    expect(u.searchParams.get("client_id")).toBe("sales-agent-admin");
    expect(u.searchParams.get("response_type")).toBe("code");
    expect(u.searchParams.has("client_secret")).toBe(false);
  });

  it("exchanges the code with the stored verifier, cleans storage and the address bar", async () => {
    const s = setup();
    const { state } = await login(s);
    const t = await s.client.completeLogin(`?code=abc&state=${state}`);
    expect(t?.accessToken).toBe("AT");
    expect(s.store.size).toBe(0);
    expect(s.replaced).toEqual(["http://localhost:5173/"]);
    const body = new URLSearchParams(s.requests.at(-1)?.body);
    expect(body.get("grant_type")).toBe("authorization_code");
    expect(body.get("code_verifier")).toHaveLength(64);
    expect(body.get("client_secret")).toBeNull();
  });

  it("rejects a mismatched state without calling the token endpoint", async () => {
    const s = setup();
    await login(s);
    await expect(s.client.completeLogin("?code=abc&state=forged")).rejects.toMatchObject({ code: "state" });
    expect(s.requests.some((r) => r.url.endsWith("/token"))).toBe(false);
    expect(s.store.size).toBe(0);
  });

  it("reports a refused sign-in and a failed exchange", async () => {
    const a = setup();
    const { state } = await login(a);
    await expect(a.client.completeLogin(`?error=access_denied&state=${state}`)).rejects.toBeInstanceOf(OidcError);
    const b = setup(() => new Response("{}", { status: 400 }));
    const st = (await login(b)).state;
    await expect(b.client.completeLogin(`?code=x&state=${st}`)).rejects.toMatchObject({ code: "exchange" });
  });

  it("is not a callback without code or error", async () => {
    expect(await setup().client.completeLogin("?foo=1")).toBeNull();
  });

  it("never writes tokens to storage", async () => {
    const s = setup();
    const { state } = await login(s);
    await s.client.completeLogin(`?code=abc&state=${state}`);
    expect([...s.store.values()].join("")).not.toContain("AT");
  });

  it("refreshes once for concurrent callers when near expiry", async () => {
    const s = setup();
    const { state } = await login(s);
    await s.client.completeLogin(`?code=abc&state=${state}`);
    expect(await s.client.accessToken()).toBe("AT");
    s.advance(290_000);
    const before = s.requests.filter((r) => r.url.endsWith("/token")).length;
    const [a, b] = await Promise.all([s.client.accessToken(), s.client.accessToken()]);
    expect(a).toBe("AT");
    expect(b).toBe("AT");
    const refreshes = s.requests.filter((r) => r.url.endsWith("/token") && r.body.includes("refresh_token")).length;
    expect(refreshes).toBe(1);
    expect(s.requests.filter((r) => r.url.endsWith("/token")).length - before).toBe(1);
  });

  it("signs out when the refresh token is rejected", async () => {
    let n = 0;
    const s = setup(() => (n++ === 0 ? new Response(JSON.stringify({ access_token: "AT", refresh_token: "RT", expires_in: 300 })) : new Response("{}", { status: 400 })));
    const { state } = await login(s);
    await s.client.completeLogin(`?code=abc&state=${state}`);
    expect(await s.client.accessToken(true)).toBeNull();
    expect(await s.client.accessToken()).toBeNull();
  });

  it("logs out through the end-session endpoint with the id token hint", async () => {
    const s = setup();
    const { state } = await login(s);
    await s.client.completeLogin(`?code=abc&state=${state}`);
    await s.client.logout();
    const u = new URL(s.navigated.at(-1) as string);
    expect(u.pathname.endsWith("/logout")).toBe(true);
    expect(u.searchParams.get("id_token_hint")).toBe("IT");
    expect(s.client.current).toBeNull();
  });
});

describe("decodeClaims", () => {
  it("reads display claims and tolerates garbage", () => {
    const jwt = `h.${btoa(JSON.stringify({ name: "N", email: "e@x.io" }))}.s`;
    expect(decodeClaims(jwt)).toMatchObject({ name: "N", email: "e@x.io" });
    expect(decodeClaims("not-a-jwt")).toEqual({});
    expect(decodeClaims(null)).toEqual({});
  });
});
