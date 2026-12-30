import { useEffect, useRef, type ReactNode } from "react";
import { ApiError } from "../api/client";
import type { Resource } from "../hooks/useResource";
import { titleCase } from "../format";

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: string; actions?: ReactNode }) {
  return (
    <header className="hero">
      <div className="hero-in">
        <div>
          <h1 id="page-title" tabIndex={-1}>
            {title}
          </h1>
          {subtitle !== undefined && <p>{subtitle}</p>}
        </div>
        {actions !== undefined && <div className="actions">{actions}</div>}
      </div>
    </header>
  );
}

export function Card({ title, sub, children, className = "" }: { title?: string; sub?: string; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className}`}>
      {title !== undefined && <h2>{title}</h2>}
      {sub !== undefined && <p className="sub">{sub}</p>}
      {children}
    </section>
  );
}

export function Stat({ label, value, hint, tone }: { label: string; value: number | string; hint?: string; tone?: "accent" | "alert" }) {
  return (
    <div className={`card stat ${tone ?? ""}`}>
      <span className="label">{label}</span>
      <span className="value">{typeof value === "number" ? value.toLocaleString() : value}</span>
      {hint !== undefined && <span className="hint">{hint}</span>}
    </div>
  );
}

export type Tone = "ok" | "warn" | "bad" | "info" | "orange" | "";
export function Badge({ tone = "", children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`badge ${tone}`}>{children}</span>;
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="state" role="status" aria-live="polite">
      <div className="spinner" aria-hidden="true" />
      <p>{label}</p>
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state">
      <h3>{title}</h3>
      {children !== undefined && <p>{children}</p>}
    </div>
  );
}

export function errorText(e: ApiError): { title: string; body: string } {
  switch (e.kind) {
    case "forbidden":
      return { title: "No access", body: "Your role does not include this section in this workspace, or you are not a member of it. Ask a workspace owner to change your role." };
    case "unauthenticated":
      return { title: "Session ended", body: "Please sign in again." };
    case "not_found":
      return { title: "Not found", body: "This item does not exist in this workspace." };
    case "rate_limited":
      return { title: "Too many requests", body: `Please wait${e.retryAfterSeconds ? ` ${e.retryAfterSeconds} seconds` : " a moment"} and try again.` };
    case "conflict":
      return { title: "Not allowed right now", body: e.detail ?? "The item is no longer in a state that allows this." };
    case "invalid":
      return { title: "Check your input", body: e.detail ?? "The server rejected the values you entered." };
    case "network":
      return { title: "Cannot reach the server", body: "Check your connection and that the API is running, then retry." };
    case "unavailable":
      return { title: "Service unavailable", body: "The server had a problem. Try again shortly." };
    default:
      return { title: "Unexpected response", body: "The server answered in a way this page does not understand." };
  }
}

export function ErrorState({ error, onRetry, compact = false }: { error: ApiError; onRetry?: () => void; compact?: boolean }) {
  const { title, body } = errorText(error);
  return (
    <div className={compact ? "notice bad" : "state"} role="alert">
      {compact ? (
        <p>
          <strong>{title}.</strong> {body}
        </p>
      ) : (
        <>
          <h3>{title}</h3>
          <p>{body}</p>
        </>
      )}
      {onRetry !== undefined && error.kind !== "forbidden" && (
        <button type="button" className="btn small" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}

/** Renders loading / error / content for a Resource. */
export function Async<T>({ res, retry, children, compact }: { res: Resource<T>; retry: () => void; children: (data: T) => ReactNode; compact?: boolean }) {
  if (res.state === "loading") return <Loading />;
  if (res.state === "error") return <ErrorState error={res.error} onRetry={retry} compact={compact} />;
  return <>{children(res.data)}</>;
}

export function NotAvailable({ title, why, missing }: { title: string; why: string; missing: string[] }) {
  return (
    <Card>
      <div className="stack">
        <div className="notice info" role="note">
          <strong>{title}.</strong> {why}
        </div>
        <div>
          <h2>What the backend would need</h2>
          <ul>
            {missing.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </div>
        <p className="muted">Nothing is simulated here: this page will be wired up when the API exists.</p>
      </div>
    </Card>
  );
}

export function statusTone(status: string): Tone {
  switch (status) {
    case "active":
    case "resolved":
      return "ok";
    case "handed_off":
    case "open":
      return "orange";
    case "acknowledged":
      return "info";
    case "closed":
      return "";
    default:
      return "";
  }
}

export function StatusBadge({ status }: { status: string }) {
  return (
    <Badge tone={statusTone(status)}>
      <span className="dot" aria-hidden="true" />
      {titleCase(status)}
    </Badge>
  );
}

/** Who is handling the conversation, derived from its status. */
export function handlingLabel(status: string): string {
  if (status === "handed_off") return "Human team";
  if (status === "closed") return "Closed";
  return "AI assistant";
}

export function ConfirmDialog({
  title,
  children,
  confirmLabel,
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}: {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const first = useRef<HTMLButtonElement>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    first.current?.focus();
    return () => previous?.focus();
  }, []);
  return (
    <div className="scrim" onMouseDown={(e) => e.target === e.currentTarget && onCancel()}>
      <div
        ref={box}
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="dlg-title"
        onKeyDown={(e) => {
          if (e.key === "Escape") onCancel();
          if (e.key === "Tab" && box.current) {
            const f = [...box.current.querySelectorAll<HTMLElement>("button:not(:disabled)")];
            const a = f[0];
            const z = f[f.length - 1];
            if (a && z && e.shiftKey && document.activeElement === a) {
              e.preventDefault();
              z.focus();
            } else if (a && z && !e.shiftKey && document.activeElement === z) {
              e.preventDefault();
              a.focus();
            }
          }
        }}
      >
        <h2 id="dlg-title">{title}</h2>
        <div>{children}</div>
        <div className="row">
          <button ref={first} type="button" className="btn" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
          <button type="button" className={`btn ${danger ? "danger" : "primary"}`} onClick={onConfirm} disabled={busy}>
            {busy ? "Working…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
