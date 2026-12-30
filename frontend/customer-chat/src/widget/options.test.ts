import { describe, expect, it } from "vitest";
import { cleanText, normaliseApiBase, optionsFromDataset, parseWidgetOptions } from "./options";

const ID = "11111111-1111-4111-8111-111111111111";
const KEY = "k".repeat(43);
const ok = (extra: Record<string, unknown> = {}, base: string | null = "https://widget.example.com") =>
  parseWidgetOptions({ tenantId: ID, tenantKey: KEY, ...extra }, base);

describe("parseWidgetOptions", () => {
  it("accepts a minimal valid setup and derives the API base from the script origin", () => {
    const r = ok();
    expect(r.ok).toBe(true);
    if (!r.ok) return;
    expect(r.options.config).toMatchObject({ apiBaseUrl: "https://widget.example.com", tenantId: ID, publicKey: KEY });
    expect(r.options).toMatchObject({ title: "Chat with us", position: "bottom-right", voiceEnabled: true });
  });

  it("rejects a missing or malformed tenant id and key, naming the setting but never echoing values", () => {
    for (const raw of [{}, { tenantId: "nope", tenantKey: KEY }, { tenantId: ID, tenantKey: "short" }, { tenantId: ID, tenantKey: `${KEY}<script>` }]) {
      const r = parseWidgetOptions(raw, "https://x.example");
      expect(r.ok).toBe(false);
      if (!r.ok) expect(JSON.stringify(r.problems)).not.toContain(KEY);
    }
  });

  it("only allows https API bases (plain http only for loopback) with no credentials, query or hash", () => {
    expect(normaliseApiBase("https://api.example.com/")).toBe("https://api.example.com");
    expect(normaliseApiBase("https://api.example.com/v1/")).toBe("https://api.example.com/v1");
    expect(normaliseApiBase("http://localhost:8000")).toBe("http://localhost:8000");
    for (const bad of ["http://api.example.com", "javascript:alert(1)", "data:text/html,x", "ftp://a.b", "https://u:p@a.b", "https://a.b/?x=1", "https://a.b/#h", "not a url", "//a.b"]) {
      expect(normaliseApiBase(bad), bad).toBeNull();
    }
    const r = ok({ apiBaseUrl: "http://evil.example" });
    expect(r.ok).toBe(false);
  });

  it("prefers an explicit data-api-base-url and fails clearly when none can be determined", () => {
    const r = ok({ apiBaseUrl: "https://api.example.com" });
    expect(r.ok && r.options.config.apiBaseUrl).toBe("https://api.example.com");
    expect(ok({}, null).ok).toBe(false);
  });

  it("keeps title and welcome as plain text: control characters removed, length capped, markup left inert", () => {
    const r = ok({ title: `  Acme\u0000 <img src=x onerror=alert(1)>  ${"x".repeat(200)}`, welcome: "Hi\n\n<b>there</b>\u202e" });
    expect(r.ok).toBe(true);
    if (!r.ok) return;
    expect(r.options.title.length).toBeLessThanOrEqual(60);
    expect([...r.options.title].some((c) => c === "\u0000" || c === "\u202e")).toBe(false);
    expect(r.options.welcome).toBe("Hi <b>there</b>"); // text only: React renders it as a text node
    expect(cleanText("a".repeat(500), 280)).toHaveLength(280);
  });

  it("accepts only #rrggbb accents and picks a readable text colour", () => {
    const light = ok({ accent: "#FFEE00" });
    expect(light.ok && light.options.accent).toBe("#ffee00");
    expect(light.ok && light.options.accentInk).toBe("#000000");
    const dark = ok({ accent: "#102040" });
    expect(dark.ok && dark.options.accentInk).toBe("#ffffff");
    for (const bad of ["red", "#fff", "url(javascript:1)", "#12345g", "#123456; background:red", "expression(1)"]) {
      const r = ok({ accent: bad });
      expect(r.ok && r.options.accent, bad).toBeUndefined();
      expect(r.ok && r.warnings.length, bad).toBeGreaterThan(0);
    }
  });

  it("restricts position to the allow-list and parses the voice switch", () => {
    expect(ok({ position: "bottom-left" }).ok && (ok({ position: "bottom-left" }) as never as { options: { position: string } }).options.position).toBe("bottom-left");
    const bad = ok({ position: "top: -9999px" });
    expect(bad.ok && bad.options.position).toBe("bottom-right");
    for (const [v, want] of [["false", false], ["0", false], ["true", true], ["", true], ["banana", true]] as const) {
      const r = ok({ voice: v });
      expect(r.ok && r.options.voiceEnabled, String(v)).toBe(want);
    }
  });

  it("ignores an invalid voice language and ignores unknown attributes", () => {
    const r = ok({ lang: "en-US; drop", tenantSecret: "x", __proto__: { x: 1 } });
    expect(r.ok && r.options.config.voiceLang).toBe("en-US");
    expect(optionsFromDataset({ tenantKey: "k", onload: "alert(1)", style: "x" } as never)).not.toHaveProperty("onload");
  });
});
