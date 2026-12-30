/**
 * Validation of everything the host page can supply. The values come from
 * attacker-influenceable places (HTML attributes, a global object), so every
 * field is checked against an allow-list or pattern, and anything that does not
 * pass is rejected or replaced by a safe default. Nothing here is a secret and
 * nothing here grants access: the backend still authorises every request.
 */
import type { AppConfig } from "../config";

export type Position = "bottom-right" | "bottom-left";

export interface WidgetOptions {
  config: AppConfig;
  title: string;
  welcome: string | undefined;
  accent: string | undefined; // #rrggbb
  accentInk: "#ffffff" | "#000000";
  position: Position;
  voiceEnabled: boolean;
}

export type OptionsResult =
  | { ok: true; options: WidgetOptions; warnings: string[] }
  | { ok: false; problems: string[] };

/** Raw, untrusted input: attribute strings or a plain object from JavaScript. */
export type RawOptions = Record<string, unknown>;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const KEY = /^[A-Za-z0-9_-]{32,256}$/;
const COLOR = /^#[0-9a-f]{6}$/i;
const LANG = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2}$/;
const MAX_TITLE = 60;
const MAX_WELCOME = 280;

function str(v: unknown): string | undefined {
  return typeof v === "string" ? v : undefined;
}

/** Strip control characters and collapse whitespace; the result is shown as text only. */
export function cleanText(value: string, max: number): string {
  // eslint-disable-next-line no-control-regex
  const stripped = value.replace(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, " ");
  return stripped.replace(/\s+/g, " ").trim().slice(0, max);
}

function isLoopback(host: string): boolean {
  return host === "localhost" || host === "127.0.0.1" || host === "[::1]";
}

/** Returns the normalised API base (origin plus optional path) or null if unsafe. */
export function normaliseApiBase(raw: string): string | null {
  let u: URL;
  try {
    u = new URL(raw.trim());
  } catch {
    return null;
  }
  if (u.username !== "" || u.password !== "" || u.search !== "" || u.hash !== "") return null;
  if (u.protocol !== "https:" && !(u.protocol === "http:" && isLoopback(u.hostname))) return null;
  return `${u.origin}${u.pathname.replace(/\/+$/, "")}`;
}

function bool(v: unknown, fallback: boolean): boolean {
  if (typeof v === "boolean") return v;
  const s = str(v)?.trim().toLowerCase();
  if (s === "true" || s === "1" || s === "") return s === "" ? fallback : true;
  if (s === "false" || s === "0") return false;
  return fallback;
}

function inkFor(hex: string): "#ffffff" | "#000000" {
  const n = parseInt(hex.slice(1), 16);
  const lin = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  const l = 0.2126 * lin((n >> 16) & 255) + 0.7152 * lin((n >> 8) & 255) + 0.0722 * lin(n & 255);
  return l > 0.4 ? "#000000" : "#ffffff";
}

/**
 * @param raw   untrusted settings from the host page
 * @param defaultApiBase  origin the widget script was served from (used if none given)
 */
export function parseWidgetOptions(raw: RawOptions, defaultApiBase: string | null): OptionsResult {
  const problems: string[] = [];
  const warnings: string[] = [];

  const tenantId = (str(raw.tenantId) ?? "").trim();
  const publicKey = (str(raw.tenantKey) ?? "").trim();
  if (!UUID.test(tenantId)) problems.push("data-tenant-id must be your tenant UUID");
  if (!KEY.test(publicKey)) problems.push("data-tenant-key is missing or not a valid public key");

  const suppliedBase = str(raw.apiBaseUrl)?.trim();
  let apiBaseUrl: string | null = null;
  if (suppliedBase !== undefined && suppliedBase !== "") {
    apiBaseUrl = normaliseApiBase(suppliedBase);
    if (apiBaseUrl === null) problems.push("data-api-base-url must be an https:// URL without credentials");
  } else if (defaultApiBase !== null) {
    apiBaseUrl = normaliseApiBase(defaultApiBase);
  }
  if (apiBaseUrl === null && problems.every((p) => !p.startsWith("data-api-base-url"))) {
    problems.push("data-api-base-url is required when the script origin cannot be determined");
  }

  if (problems.length > 0 || apiBaseUrl === null) return { ok: false, problems };

  const title = cleanText(str(raw.title) ?? "", MAX_TITLE) || "Chat with us";
  const welcomeRaw = cleanText(str(raw.welcome) ?? "", MAX_WELCOME);
  const welcome = welcomeRaw === "" ? undefined : welcomeRaw;

  let accent: string | undefined;
  const accentRaw = str(raw.accent)?.trim();
  if (accentRaw !== undefined && accentRaw !== "") {
    if (COLOR.test(accentRaw)) accent = accentRaw.toLowerCase();
    else warnings.push("data-accent ignored: use a #rrggbb colour");
  }

  const positionRaw = str(raw.position)?.trim();
  let position: Position = "bottom-right";
  if (positionRaw === "bottom-left" || positionRaw === "bottom-right") position = positionRaw;
  else if (positionRaw !== undefined && positionRaw !== "") warnings.push("data-position ignored");

  const langRaw = str(raw.lang)?.trim();
  const voiceLang = langRaw !== undefined && LANG.test(langRaw) ? langRaw : "en-US";

  return {
    ok: true,
    warnings,
    options: {
      config: { apiBaseUrl, tenantId, publicKey, voiceLang, requestTimeoutMs: 60000 },
      title,
      welcome,
      accent,
      accentInk: accent === undefined ? "#ffffff" : inkFor(accent),
      position,
      voiceEnabled: bool(raw.voice, true),
    },
  };
}

/** Reads data-* attributes of the script element. Only known names are read. */
export function optionsFromDataset(ds: DOMStringMap): RawOptions {
  return {
    tenantId: ds.tenantId,
    tenantKey: ds.tenantKey,
    apiBaseUrl: ds.apiBaseUrl,
    title: ds.title,
    welcome: ds.welcome,
    accent: ds.accent,
    position: ds.position,
    voice: ds.voice,
    lang: ds.lang,
  };
}
