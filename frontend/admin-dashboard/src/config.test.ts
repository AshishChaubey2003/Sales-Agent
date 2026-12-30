import { describe, expect, it } from "vitest";
import { readConfig } from "./config";

const ok = { VITE_OIDC_ISSUER: "https://idp.example/realms/r/" };
describe("readConfig", () => {
  it("applies safe defaults and trims slashes", () => {
    const r = readConfig(ok);
    expect(r.ok && r.config).toMatchObject({ oidcIssuer: "https://idp.example/realms/r", oidcClientId: "sales-agent-admin", apiBase: "/api", defaultTenantId: null });
  });
  it("requires an issuer", () => {
    expect(readConfig({}).ok).toBe(false);
  });
  it("rejects a bad tenant id, api base and widget URLs", () => {
    const r = readConfig({ ...ok, VITE_TENANT_ID: "nope", VITE_API_BASE_URL: "ftp://x", VITE_WIDGET_SCRIPT_URL: "javascript:alert(1)" });
    expect(!r.ok && r.problems.length).toBe(3);
  });
  it("accepts a UUID tenant and absolute API URL", () => {
    const r = readConfig({ ...ok, VITE_TENANT_ID: "123e4567-e89b-12d3-a456-426614174000", VITE_API_BASE_URL: "https://api.example.com" });
    expect(r.ok).toBe(true);
  });
});
