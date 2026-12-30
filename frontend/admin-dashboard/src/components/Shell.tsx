import { useEffect, useRef, useState, type ReactNode } from "react";
import { useAuth } from "../auth/AuthProvider";
import { href } from "../router";
import { useWorkspace } from "../workspace";

export interface NavItem {
  key: string;
  label: string;
  icon: string;
  soon?: boolean;
}

export const NAV: NavItem[] = [
  { key: "overview", label: "Overview", icon: "▦" },
  { key: "conversations", label: "Conversations", icon: "✉" },
  { key: "leads", label: "Leads", icon: "◎" },
  { key: "handoffs", label: "Human handoffs", icon: "☎" },
  { key: "widget", label: "Widget settings", icon: "⚙" },
  { key: "knowledge", label: "Knowledge base", icon: "▤", soon: true },
  { key: "ai", label: "AI settings", icon: "✦" },
  { key: "account", label: "Team & account", icon: "☺" },
];

export function Shell({ current, children }: { current: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const auth = useAuth();
  const ws = useWorkspace();
  const menuBtn = useRef<HTMLButtonElement>(null);
  const claims = auth.state.status === "signed_in" ? auth.state.claims : {};
  const who = claims.name ?? claims.preferred_username ?? claims.email ?? "Signed in";

  // Move focus to the page title after navigation so keyboard and screen-reader users land on the new page.
  useEffect(() => {
    document.getElementById("page-title")?.focus({ preventScroll: false });
    // eslint-disable-next-line react-hooks/set-state-in-effect -- close the mobile drawer after navigating
    setOpen(false);
  }, [current]);
  useEffect(() => {
    if (!open) return;
    const on = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        menuBtn.current?.focus();
      }
    };
    document.addEventListener("keydown", on);
    return () => document.removeEventListener("keydown", on);
  }, [open]);

  return (
    <div className="app">
      <a className="skip" href="#main">
        Skip to content
      </a>
      <header className="mobile-bar">
        <button ref={menuBtn} type="button" className="btn" aria-expanded={open} aria-controls="sidebar" aria-label="Open menu" onClick={() => setOpen(true)}>
          ☰
        </button>
        <strong>Sales-Agent Admin</strong>
        <span aria-hidden="true" style={{ width: 44 }} />
      </header>
      {open && <div className="scrim-nav" onClick={() => setOpen(false)} aria-hidden="true" />}
      <aside id="sidebar" className={`side ${open ? "open" : ""}`} aria-label="Sidebar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            S
          </span>
          <span>
            Sales-Agent<small>Admin</small>
          </span>
        </div>
        <nav className="nav" aria-label="Main">
          {NAV.map((n) => (
            <a key={n.key} href={href(n.key)} aria-current={current === n.key ? "page" : undefined}>
              <span className="ico" aria-hidden="true">
                {n.icon}
              </span>
              {n.label}
              {n.soon && <span className="soon" title="No backend API yet">No API</span>}
            </a>
          ))}
        </nav>
        <div className="side-foot">
          <div>
            <span>Signed in as</span>
            <strong title={who}>{who}</strong>
          </div>
          <div>
            <span>Workspace</span>
            <strong className="mono" title={ws.tenantId}>
              {ws.tenantId.slice(0, 8)}…
            </strong>
          </div>
          <button type="button" className="btn small" onClick={ws.switchWorkspace}>
            Switch workspace
          </button>
          <button type="button" className="btn small" onClick={auth.signOut}>
            Sign out
          </button>
        </div>
      </aside>
      <main className="main" id="main">
        {children}
      </main>
    </div>
  );
}
