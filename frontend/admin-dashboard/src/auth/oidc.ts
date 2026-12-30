/**
 * Minimal OpenID Connect authorization-code + PKCE client for the public Keycloak client.
 * Tokens live in memory only. The only thing kept in sessionStorage is the PKCE verifier and
 * state for the duration of the redirect, removed as soon as the callback is handled.
 */
import { challengeFor, randomString } from "./pkce";

export interface OidcSettings {
  issuer: string;
  clientId: string;
  redirectUri: string;
}

export interface Tokens {
  accessToken: string;
  refreshToken: string | null;
  idToken: string | null;
  expiresAt: number; // ms epoch
}

export interface Claims {
  sub?: string;
  name?: string;
  email?: string;
  preferred_username?: string;
}

interface Discovery {
  authorization_endpoint: string;
  token_endpoint: string;
  end_session_endpoint?: string;
}

export interface OidcDeps {
  fetch: typeof fetch;
  storage: Pick<Storage, "getItem" | "setItem" | "removeItem">;
  navigate: (url: string) => void;
  now: () => number;
  crypto: Crypto;
  replaceUrl: (url: string) => void;
}

const K_STATE = "sa.admin.oidc.state";
const K_VERIFIER = "sa.admin.oidc.verifier";
export const SKEW_MS = 30_000;

export class OidcError extends Error {
  constructor(readonly code: "discovery" | "state" | "denied" | "exchange" | "expired") {
    super(code); // never include token or code values in messages
  }
}

export function decodeClaims(jwt: string | null): Claims {
  if (jwt === null) return {};
  try {
    const part = jwt.split(".")[1];
    if (part === undefined) return {};
    const json = atob(part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "="));
    const raw: unknown = JSON.parse(new TextDecoder().decode(Uint8Array.from(json, (c) => c.charCodeAt(0))));
    if (typeof raw !== "object" || raw === null) return {};
    const o = raw as Record<string, unknown>;
    const pick = (k: string) => (typeof o[k] === "string" ? (o[k] as string).slice(0, 200) : undefined);
    return { sub: pick("sub"), name: pick("name"), email: pick("email"), preferred_username: pick("preferred_username") };
  } catch {
    return {};
  }
}

export class OidcClient {
  private discovery: Promise<Discovery> | null = null;
  private tokens: Tokens | null = null;
  private refreshing: Promise<Tokens | null> | null = null;

  constructor(
    private readonly s: OidcSettings,
    private readonly d: OidcDeps,
  ) {}

  private async meta(): Promise<Discovery> {
    this.discovery ??= (async () => {
      const res = await this.d.fetch(`${this.s.issuer}/.well-known/openid-configuration`);
      if (!res.ok) throw new OidcError("discovery");
      const j: unknown = await res.json();
      const o = j as Partial<Discovery>;
      if (typeof o.authorization_endpoint !== "string" || typeof o.token_endpoint !== "string") throw new OidcError("discovery");
      const out: Discovery = { authorization_endpoint: o.authorization_endpoint, token_endpoint: o.token_endpoint };
      if (typeof o.end_session_endpoint === "string") out.end_session_endpoint = o.end_session_endpoint;
      return out;
    })();
    try {
      return await this.discovery;
    } catch (e) {
      this.discovery = null; // allow retry
      throw e instanceof OidcError ? e : new OidcError("discovery");
    }
  }

  get current(): Tokens | null {
    return this.tokens;
  }

  async beginLogin(): Promise<void> {
    const m = await this.meta();
    const state = randomString(32, this.d.crypto);
    const verifier = randomString(64, this.d.crypto);
    this.d.storage.setItem(K_STATE, state);
    this.d.storage.setItem(K_VERIFIER, verifier);
    const u = new URL(m.authorization_endpoint);
    u.search = new URLSearchParams({
      client_id: this.s.clientId,
      redirect_uri: this.s.redirectUri,
      response_type: "code",
      scope: "openid",
      state,
      code_challenge: await challengeFor(verifier, this.d.crypto),
      code_challenge_method: "S256",
    }).toString();
    this.d.navigate(u.toString());
  }

  /** Handles ?code=...&state=... (returns tokens) or ?error=... (throws); null when not a callback. */
  async completeLogin(search: string): Promise<Tokens | null> {
    const q = new URLSearchParams(search);
    const hasCode = q.has("code");
    if (!hasCode && !q.has("error")) return null;
    const expected = this.d.storage.getItem(K_STATE);
    const verifier = this.d.storage.getItem(K_VERIFIER);
    this.d.storage.removeItem(K_STATE);
    this.d.storage.removeItem(K_VERIFIER);
    this.d.replaceUrl(this.s.redirectUri); // drop code/state from the address bar and history
    if (expected === null || q.get("state") !== expected) throw new OidcError("state");
    if (!hasCode) throw new OidcError("denied");
    if (verifier === null) throw new OidcError("state");
    const m = await this.meta();
    const t = await this.token(m, new URLSearchParams({
      grant_type: "authorization_code",
      client_id: this.s.clientId,
      code: q.get("code") ?? "",
      redirect_uri: this.s.redirectUri,
      code_verifier: verifier,
    }));
    if (t === null) throw new OidcError("exchange");
    return t;
  }

  private async token(m: Discovery, body: URLSearchParams): Promise<Tokens | null> {
    let res: Response;
    try {
      res = await this.d.fetch(m.token_endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body,
        credentials: "omit",
      });
    } catch {
      throw new OidcError("exchange");
    }
    if (!res.ok) return null;
    const j = (await res.json()) as Record<string, unknown>;
    if (typeof j.access_token !== "string") return null;
    const expiresIn = typeof j.expires_in === "number" ? j.expires_in : 60;
    this.tokens = {
      accessToken: j.access_token,
      refreshToken: typeof j.refresh_token === "string" ? j.refresh_token : null,
      idToken: typeof j.id_token === "string" ? j.id_token : (this.tokens?.idToken ?? null),
      expiresAt: this.d.now() + expiresIn * 1000,
    };
    return this.tokens;
  }

  /** A valid access token, refreshing first if it is about to expire. null = signed out. */
  async accessToken(force = false): Promise<string | null> {
    const t = this.tokens;
    if (t === null) return null;
    if (!force && t.expiresAt - this.d.now() > SKEW_MS) return t.accessToken;
    if (t.refreshToken === null) {
      this.tokens = null;
      return null;
    }
    this.refreshing ??= (async () => {
      try {
        const m = await this.meta();
        const next = await this.token(m, new URLSearchParams({
          grant_type: "refresh_token",
          client_id: this.s.clientId,
          refresh_token: t.refreshToken ?? "",
        }));
        if (next === null) this.tokens = null;
        return next;
      } catch {
        return this.tokens; // transient failure: keep what we have; the API will answer 401 if it is dead
      } finally {
        this.refreshing = null;
      }
    })();
    const next = await this.refreshing;
    return next?.accessToken ?? null;
  }

  async logout(): Promise<void> {
    const idToken = this.tokens?.idToken ?? null;
    this.tokens = null;
    try {
      const m = await this.meta();
      if (m.end_session_endpoint !== undefined) {
        const u = new URL(m.end_session_endpoint);
        u.searchParams.set("client_id", this.s.clientId);
        u.searchParams.set("post_logout_redirect_uri", this.s.redirectUri);
        if (idToken !== null) u.searchParams.set("id_token_hint", idToken);
        this.d.navigate(u.toString());
        return;
      }
    } catch {
      /* fall through to a local sign-out */
    }
    this.d.navigate(this.s.redirectUri);
  }

  setTokensForTest(t: Tokens | null): void {
    this.tokens = t;
  }
}

export function browserDeps(): OidcDeps {
  return {
    fetch: (...a) => fetch(...a),
    storage: window.sessionStorage,
    navigate: (url) => window.location.assign(url),
    now: () => Date.now(),
    crypto: window.crypto,
    replaceUrl: (url) => window.history.replaceState(null, "", url),
  };
}
