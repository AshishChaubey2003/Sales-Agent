import { afterEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor } from "@testing-library/react";
import { CONFIG, baseRoutes, makeApi } from "../test/helpers";
import { destroyWidget, initWidget, scriptOrigin } from "./init";
import { mountWidget } from "./mount";
import { parseWidgetOptions } from "./options";

const good = () => {
  const r = parseWidgetOptions({ tenantId: CONFIG.tenantId, tenantKey: CONFIG.publicKey }, "https://widget.example.com");
  if (!r.ok) throw new Error("bad fixture");
  return r.options;
};

afterEach(() => {
  document.body.innerHTML = "";
});

describe("shadow DOM isolation", () => {
  it("mounts exactly one host element and keeps the widget's styles and markup inside the shadow root", async () => {
    const m = mountWidget({ options: good(), shadowMode: "open" });
    await waitFor(() => expect(m.host.shadowRoot?.querySelector(".widget-launcher")).not.toBeNull());
    const hosts = document.querySelectorAll("[data-sales-agent-widget]");
    expect(hosts).toHaveLength(1);
    expect(document.querySelector(".widget-launcher")).toBeNull(); // not in the light DOM
    expect(document.head.querySelector("style")).toBeNull(); // no <style> leaked into the page
    expect(m.host.shadowRoot?.querySelector("style")?.textContent).toContain(".widget-launcher");
    m.destroy();
  });

  it("uses a closed shadow root in production so host scripts cannot reach into it", () => {
    const m = mountWidget({ options: good() });
    expect(m.host.shadowRoot).toBeNull();
    m.destroy();
  });

  it("stops key events from reaching host-page shortcuts", async () => {
    const m = mountWidget({ options: good(), shadowMode: "open" });
    await waitFor(() => expect(m.host.shadowRoot?.querySelector(".widget-launcher")).not.toBeNull());
    const seen = vi.fn();
    document.addEventListener("keydown", seen);
    const launcher = m.host.shadowRoot!.querySelector<HTMLElement>(".widget-launcher")!;
    launcher.dispatchEvent(new KeyboardEvent("keydown", { key: "k", bubbles: true, composed: true }));
    expect(seen).not.toHaveBeenCalled();
    document.removeEventListener("keydown", seen);
    m.destroy();
  });

  it("destroy removes the host element and unmounts the chat", async () => {
    const m = mountWidget({ options: good(), shadowMode: "open" });
    await waitFor(() => expect(m.host.shadowRoot?.querySelector(".widget-launcher")).not.toBeNull());
    act(() => m.open());
    m.destroy();
    expect(document.querySelector("[data-sales-agent-widget]")).toBeNull();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("does not add a network request while only the launcher is shown", () => {
    const { calls } = makeApi(baseRoutes());
    const m = mountWidget({ options: good(), shadowMode: "open" });
    expect(calls).toHaveLength(0);
    m.destroy();
  });
});

describe("initialisation", () => {
  const holder = () => ({}) as object;
  const raw = { tenantId: CONFIG.tenantId, tenantKey: CONFIG.publicKey };

  it("mounts once and refuses a second initialisation", () => {
    const h = holder();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const events: string[] = [];
    window.addEventListener("sales-agent:error", (e) => events.push((e as CustomEvent).detail.code), { once: true });
    expect(initWidget(raw, "https://widget.example.com", h)).toBe("mounted");
    expect(initWidget(raw, "https://widget.example.com", h)).toBe("duplicate");
    expect(document.querySelectorAll("[data-sales-agent-widget]")).toHaveLength(1);
    expect(events).toEqual(["duplicate"]);
    destroyWidget(h);
    expect(document.querySelectorAll("[data-sales-agent-widget]")).toHaveLength(0);
    expect(initWidget(raw, "https://widget.example.com", h)).toBe("mounted"); // can start again after destroy
    destroyWidget(h);
    warn.mockRestore();
  });

  it("does not throw into the host page on bad configuration, mounts nothing, and logs no values", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const bad = { tenantId: "x", tenantKey: "SECRET-LOOKING-VALUE" };
    expect(() => initWidget(bad, "https://widget.example.com", holder())).not.toThrow();
    expect(initWidget(bad, "https://widget.example.com", holder())).toBe("invalid");
    expect(document.querySelectorAll("[data-sales-agent-widget]")).toHaveLength(0);
    expect(warn.mock.calls.flat().join(" ")).not.toContain("SECRET-LOOKING-VALUE");
    warn.mockRestore();
  });

  it("derives the script origin and ignores unusable script tags", () => {
    const s = document.createElement("script");
    s.src = "https://cdn.example.com/path/widget.js?v=1";
    expect(scriptOrigin(s)).toBe("https://cdn.example.com");
    expect(scriptOrigin(document.createElement("script"))).toBeNull();
    expect(scriptOrigin(null)).toBeNull();
  });
});
