/**
 * Script entry (built to widget.js). Reads its own <script> tag, validates the
 * settings, and mounts exactly one widget. Every failure is contained: the host
 * page must never see an exception from here.
 */
import { destroyWidget, initWidget, report, scriptOrigin, GUARD, type Holder, type SalesAgentApi } from "./init";
import { optionsFromDataset } from "./options";

function run(): void {
  try {
    const script =
      (document.currentScript as HTMLScriptElement | null) ??
      document.querySelector<HTMLScriptElement>("script[data-tenant-key][src*='widget']");
    if (script === null) {
      report("no_script_tag", ["could not find the widget script tag"]);
      return;
    }
    const start = () => initWidget(optionsFromDataset(script.dataset), scriptOrigin(script));
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
    else start();

    const api: SalesAgentApi = {
      open: () => (window as Holder)[GUARD]?.open(),
      close: () => (window as Holder)[GUARD]?.close(),
      destroy: () => destroyWidget(),
    };
    (window as unknown as { SalesAgentWidget?: SalesAgentApi }).SalesAgentWidget ??= api;
  } catch {
    report("init_failed", ["unexpected error during start-up"]);
  }
}

run();
