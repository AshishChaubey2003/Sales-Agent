import { createRoot, type Root } from "react-dom/client";
import type { ChatApi } from "../api/client";
import chatCss from "../chat.css?inline";
import type { WidgetOptions } from "./options";
import { Widget, type WidgetControl } from "./Widget";
import widgetCss from "./widget.css?inline";

export interface MountedWidget {
  host: HTMLElement;
  open(): void;
  close(): void;
  destroy(): void;
}

export interface MountParams {
  options: WidgetOptions;
  /** Test seam only: production passes nothing and a real ChatApi is built. */
  api?: ChatApi;
  doc?: Document;
  defaultOpen?: boolean;
  /** Test seam only. Production always uses a closed shadow root. */
  shadowMode?: "open" | "closed";
}

/**
 * Renders the widget into a closed shadow root attached to one new element on the
 * page. Host CSS cannot reach into the shadow tree and widget CSS cannot leak out.
 */
export function mountWidget({ options, api, doc = document, defaultOpen, shadowMode = "closed" }: MountParams): MountedWidget {
  const host = doc.createElement("div");
  host.setAttribute("data-sales-agent-widget", "");
  const shadow = host.attachShadow({ mode: shadowMode });

  const style = doc.createElement("style");
  style.textContent = `${chatCss}\n${widgetCss}`;
  const mountPoint = doc.createElement("div");
  shadow.append(style, mountPoint);

  // Key presses typed into the chat must not trigger the host page's keyboard shortcuts.
  for (const type of ["keydown", "keyup", "keypress"] as const) {
    mountPoint.addEventListener(type, (e) => e.stopPropagation());
  }

  let control: WidgetControl | null = null;
  const root: Root = createRoot(mountPoint);
  root.render(
    <Widget
      options={options}
      api={api}
      defaultOpen={defaultOpen}
      onReady={(c) => {
        control = c;
      }}
    />,
  );
  (doc.body ?? doc.documentElement).append(host);

  return {
    host,
    open: () => control?.open(),
    close: () => control?.close(),
    destroy: () => {
      root.unmount(); // runs effect cleanup: microphone and speech are stopped
      host.remove();
    },
  };
}
