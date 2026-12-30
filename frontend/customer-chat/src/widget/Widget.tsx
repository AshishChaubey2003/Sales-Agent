import { useCallback, useEffect, useId, useRef, useState, type CSSProperties } from "react";
import type { ChatApi } from "../api/client";
import { ChatPanel } from "../components/ChatPanel";
import type { WidgetOptions } from "./options";

export interface WidgetControl {
  open(): void;
  close(): void;
}

interface Props {
  options: WidgetOptions;
  api?: ChatApi;
  /** Lets the loader open/close the widget from outside (window.SalesAgentWidget). */
  onReady?: (control: WidgetControl) => void;
  defaultOpen?: boolean;
}

export function Widget({ options, api, onReady, defaultOpen = false }: Props) {
  const [open, setOpen] = useState(defaultOpen);
  // The chat session is created the first time the visitor opens the panel, not on page load.
  const [everOpened, setEverOpened] = useState(defaultOpen);
  const launcher = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const wasOpen = useRef(defaultOpen);
  const panel = useRef<HTMLElement>(null);

  const show = useCallback(() => {
    setEverOpened(true);
    setOpen(true);
  }, []);
  const hide = useCallback(() => setOpen(false), []);

  useEffect(() => {
    onReady?.({ open: show, close: hide });
  }, [onReady, show, hide]);

  useEffect(() => {
    // Return focus to the launcher after closing (not on first render).
    if (wasOpen.current && !open) launcher.current?.focus();
    // Move keyboard focus into the dialog when it opens (not on first paint).
    if (!wasOpen.current && open) panel.current?.focus();
    wasOpen.current = open;
  }, [open]);

  const style: CSSProperties & Record<string, string> = {};
  if (options.accent !== undefined) {
    style["--brand"] = options.accent;
    style["--brand-ink"] = options.accentInk;
  }

  return (
    <div className={`chat-root theme-auto widget-root pos-${options.position}`} style={style}>
      {everOpened && (
        <section
          id={panelId}
          ref={panel}
          tabIndex={-1}
          role="dialog"
          aria-label={options.title}
          className="widget-panel"
          hidden={!open}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              hide();
            }
          }}
        >
          <ChatPanel
            config={options.config}
            api={api}
            title={options.title}
            welcome={options.welcome}
            voiceEnabled={options.voiceEnabled}
            active={open}
            onClose={hide}
          />
        </section>
      )}
      <button
        ref={launcher}
        type="button"
        className="widget-launcher"
        aria-expanded={open}
        aria-controls={everOpened ? panelId : undefined}
        aria-label={open ? "Close chat" : `Open chat: ${options.title}`}
        onClick={() => (open ? hide() : show())}
      >
        <span aria-hidden="true">{open ? "✕" : "💬"}</span>
      </button>
    </div>
  );
}
