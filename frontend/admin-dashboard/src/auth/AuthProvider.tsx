import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { decodeClaims, OidcError, type Claims, type OidcClient } from "./oidc";

export type AuthState =
  | { status: "loading" }
  | { status: "signed_out"; error: string | null }
  | { status: "signed_in"; claims: Claims };

interface AuthApi {
  state: AuthState;
  signIn: () => void;
  signOut: () => void;
  getToken: (force: boolean) => Promise<string | null>;
  /** Called by the API client when the server says the session is over. */
  expire: () => void;
}

const Ctx = createContext<AuthApi | null>(null);
const RETURN = "sa.admin.return"; // the page you were on (a #/route, not a secret), restored after the login redirect
const FLAG = "sa.admin.signedin"; // not a secret: only says "try a silent single-sign-on redirect on load"

export function useAuth(): AuthApi {
  const v = useContext(Ctx);
  if (v === null) throw new Error("AuthProvider missing");
  return v;
}

const MESSAGES: Record<OidcError["code"], string> = {
  discovery: "The login server could not be reached. Check that Keycloak is running and VITE_OIDC_ISSUER is correct.",
  state: "The sign-in response did not match this browser session. Please try again.",
  denied: "Sign-in was cancelled or refused.",
  exchange: "Sign-in could not be completed. Please try again.",
  expired: "Your session ended. Please sign in again.",
};

export function AuthProvider({ client, search, children }: { client: OidcClient; search: string; children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" });
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return; // StrictMode runs effects twice; the one-time code must be used once
    started.current = true;
    void (async () => {
      try {
        const t = await client.completeLogin(search);
        if (t !== null) {
          localStorage.setItem(FLAG, "1");
          const back = sessionStorage.getItem(RETURN);
          sessionStorage.removeItem(RETURN);
          if (back !== null && /^#\/[\w/%-]*$/.test(back)) window.location.hash = back;
          setState({ status: "signed_in", claims: decodeClaims(t.idToken ?? t.accessToken) });
          return;
        }
        if (localStorage.getItem(FLAG) === "1") {
          sessionStorage.setItem(RETURN, window.location.hash);
          await client.beginLogin(); // silent single sign-on redirect after a reload
          return;
        }
        setState({ status: "signed_out", error: null });
      } catch (e) {
        localStorage.removeItem(FLAG);
        setState({ status: "signed_out", error: MESSAGES[e instanceof OidcError ? e.code : "exchange"] });
      }
    })();
  }, [client, search]);

  const signIn = useCallback(() => {
    sessionStorage.setItem(RETURN, window.location.hash);
    client
      .beginLogin().catch((e: unknown) => setState({ status: "signed_out", error: MESSAGES[e instanceof OidcError ? e.code : "discovery"] }));
  }, [client]);
  const signOut = useCallback(() => {
    localStorage.removeItem(FLAG);
    void client.logout();
  }, [client]);
  const expire = useCallback(() => {
    localStorage.removeItem(FLAG);
    setState({ status: "signed_out", error: MESSAGES.expired });
  }, []);
  const getToken = useCallback((force: boolean) => client.accessToken(force), [client]);

  const value = useMemo(() => ({ state, signIn, signOut, getToken, expire }), [state, signIn, signOut, getToken, expire]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
