import { describe, expect, it } from "vitest";
import { base64Url, challengeFor, randomString } from "./pkce";

describe("pkce", () => {
  it("matches the RFC 7636 appendix B example", async () => {
    expect(await challengeFor("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")).toBe("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
  });
  it("makes URL-safe random strings of the requested length", () => {
    const s = randomString(64);
    expect(s).toHaveLength(64);
    expect(s).toMatch(/^[A-Za-z0-9\-._~]+$/);
    expect(randomString(64)).not.toBe(s);
  });
  it("base64url has no padding or unsafe characters", () => {
    expect(base64Url(new Uint8Array([251, 255, 254]))).toBe("-__-");
  });
});
