/**
 * Initialisation logic, separate from the script entry so it can be tested. Every failure is contained: the host
 * page must never see an exception from here, and nothing sensitive is logged.
 */
import { mountWidget, type MountedWidget } from "./mount";
import { parseWidgetOptions, type RawOptions } from "./options";

export const GUARD = Symbol.for("sales-agent.widget.instance");

export interface Holder {
  [GUARD]?: MountedWidget;
}

export interface SalesAgentApi {
  open(): void;
  close(): void;
  destroy(): void;
}

export type InitResult = "mounted" | "duplicate" | "invalid" | "error";

export function report(code: string, detail: string[]): void {
  try {
    window.dispatchEvent(new CustomEvent("sales-agent:error", { detail: { code, problems: detail } }));
    // Messages contain setting names only, never values.
    console.warn(`[Sales-Agent widget] ${code}: ${detail.join("; ")}`);
  } catch {
    /* never throw into the host page */
  }
}

export function scriptOrigin(script: HTMLScriptElement | null): string | null {
  if (script === null || script.src === "") return null;
  try {
    return new URL(script.src, document.baseURI).origin;
  } catch {
    return null;
  }
}

export function initWidget(raw: RawOptions, defaultApiBase: string | null, target: object = window): InitResult {
  const holder = target as Holder;
  if (holder[GUARD] !== undefined) {
    report("duplicate", ["widget already initialised on this page"]);
    return "duplicate";
  }
  const parsed = parseWidgetOptions(raw, defaultApiBase);
  if (!parsed.ok) {
    report("invalid_config", parsed.problems);
    return "invalid";
  }
  if (parsed.warnings.length > 0) report("config_warning", parsed.warnings);
  try {
    holder[GUARD] = mountWidget({ options: parsed.options });
    return "mounted";
  } catch {
    report("mount_failed", ["could not render the widget"]);
    return "error";
  }
}

export function destroyWidget(target: object = window): void {
  const holder = target as Holder;
  holder[GUARD]?.destroy();
  delete holder[GUARD];
}

