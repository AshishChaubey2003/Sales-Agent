import { describe, expect, it } from "vitest";
import { readConfig } from "./config";

const good = {
  VITE_API_BASE_URL: "http://localhost:8001/",
  VITE_TENANT_ID: "11111111-1111-4111-8111-111111111111",
  VITE_PUBLIC_KEY: "k".repeat(43),
};

describe("readConfig", () => {
  it("accepts a complete public configuration and trims the base url", () => {
    const r = readConfig(good);
    expect(r.ok && r.config.apiBaseUrl).toBe("http://localhost:8001");
    expect(r.ok && r.config.voiceLang).toBe("en-US");
  });
  it("reports every problem instead of starting half configured", () => {
    const r = readConfig({ VITE_API_BASE_URL: "ftp://x" });
    expect(r.ok).toBe(false);
    expect(!r.ok && r.problems).toHaveLength(3);
  });
  it("allows a same-origin (empty) base url", () => {
    expect(readConfig({ ...good, VITE_API_BASE_URL: "" }).ok).toBe(true);
  });
  it("falls back to a safe timeout", () => {
    const r = readConfig({ ...good, VITE_REQUEST_TIMEOUT_MS: "5" });
    expect(r.ok && r.config.requestTimeoutMs).toBe(60000);
  });
});
