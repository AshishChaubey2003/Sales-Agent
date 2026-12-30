/** PKCE helpers (RFC 7636) on top of WebCrypto. */
const ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~";

export function base64Url(bytes: Uint8Array): string {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Unbiased random string from the URL-safe alphabet (rejection sampling). */
export function randomString(length: number, c: Crypto = crypto): string {
  let out = "";
  while (out.length < length) {
    const buf = c.getRandomValues(new Uint8Array(length * 2));
    for (const b of buf) {
      if (b < 256 - (256 % ALPHABET.length) && out.length < length) out += ALPHABET[b % ALPHABET.length];
    }
  }
  return out;
}

export async function challengeFor(verifier: string, c: Crypto = crypto): Promise<string> {
  const digest = await c.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}
