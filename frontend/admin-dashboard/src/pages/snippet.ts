export interface SnippetOptions {
  scriptUrl: string;
  apiUrl: string;
  tenantId: string;
  publicKey: string;
  title: string;
  welcome: string;
  accent: string;
  position: "bottom-right" | "bottom-left";
  voice: boolean; // false adds data-voice="false" (text chat only)
}

export const ACCENT_RE = /^#[0-9a-fA-F]{6}$/;

/** HTML-attribute escaping so a title or welcome message can never break out of the attribute. */
export function escapeAttr(v: string): string {
  return v.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\r?\n/g, " ");
}

export function validateOptions(o: Pick<SnippetOptions, "title" | "welcome" | "accent">): string[] {
  const p: string[] = [];
  if (o.title.length > 60) p.push("Title can be at most 60 characters.");
  if (o.welcome.length > 280) p.push("Welcome message can be at most 280 characters.");
  if (o.accent !== "" && !ACCENT_RE.test(o.accent)) p.push("Accent colour must look like #f26a1b.");
  return p;
}

export function buildSnippet(o: SnippetOptions): string {
  const attrs: [string, string][] = [
    ["src", o.scriptUrl],
    ["data-tenant-id", o.tenantId],
    ["data-tenant-key", o.publicKey],
    ["data-api-base-url", o.apiUrl],
  ];
  if (o.title.trim() !== "") attrs.push(["data-title", o.title.trim()]);
  if (o.welcome.trim() !== "") attrs.push(["data-welcome", o.welcome.trim()]);
  if (ACCENT_RE.test(o.accent)) attrs.push(["data-accent", o.accent.toLowerCase()]);
  if (o.position !== "bottom-right") attrs.push(["data-position", o.position]);
  if (!o.voice) attrs.push(["data-voice", "false"]);
  const body = attrs.map(([k, v]) => `  ${k}="${escapeAttr(v)}"`).join("\n");
  return `<script\n${body}\n  defer\n></script>`;
}

/** Same rules the server applies at a high level, so people get quick feedback; the server stays the authority. */
export function checkOrigin(raw: string): string | null {
  const v = raw.trim();
  if (v === "") return "Enter an origin such as https://shop.example.com";
  let u: URL;
  try {
    u = new URL(v);
  } catch {
    return "That is not a valid URL. Use the form https://shop.example.com";
  }
  if (u.protocol !== "https:" && u.protocol !== "http:") return "Only http and https origins are allowed.";
  if (u.pathname !== "/" || u.search !== "" || u.hash !== "" || u.username !== "") return "Use the origin only: scheme, host and optional port, with no path.";
  return null;
}
