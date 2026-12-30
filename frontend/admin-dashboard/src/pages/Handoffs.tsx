import { useState } from "react";
import { ApiError } from "../api/client";
import type { Handoff } from "../api/types";
import { Async, Card, EmptyState, ErrorState, PageHeader, StatusBadge } from "../components/ui";
import { formatDateTime, shortId, timeAgo } from "../format";
import { useResource } from "../hooks/useResource";
import { href } from "../router";
import { useWorkspace } from "../workspace";

/** Acknowledge / resolve buttons. The server decides whether the move is allowed (409 otherwise). */
export function HandoffActions({ h, onChanged }: { h: Handoff; onChanged: () => void }) {
  const { api } = useWorkspace();
  const [busy, setBusy] = useState<"ack" | "resolve" | null>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  if (h.status === "resolved") return <p className="muted">Resolved {formatDateTime(h.resolved_at)}</p>;
  const run = async (which: "ack" | "resolve") => {
    setBusy(which);
    setErr(null);
    try {
      await (which === "ack" ? api.acknowledgeHandoff(h.id) : api.resolveHandoff(h.id));
      onChanged();
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError("network", 0));
      if (e instanceof ApiError && e.kind === "conflict") onChanged(); // someone else moved it: show the fresh state
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="row">
        {h.status === "open" && (
          <button type="button" className="btn small dark" disabled={busy !== null} onClick={() => void run("ack")}>
            {busy === "ack" ? "Working…" : "Acknowledge"}
          </button>
        )}
        <button type="button" className="btn small primary" disabled={busy !== null} onClick={() => void run("resolve")}>
          {busy === "resolve" ? "Working…" : "Mark resolved"}
        </button>
      </div>
      {err !== null && <ErrorState error={err} compact />}
    </div>
  );
}

const TABS: { key: string; label: string; status: string }[] = [
  { key: "open", label: "Pending", status: "open" },
  { key: "acknowledged", label: "In progress", status: "acknowledged" },
  { key: "resolved", label: "History", status: "resolved" },
  { key: "all", label: "All", status: "" },
];

export function Handoffs() {
  const { api } = useWorkspace();
  const [tab, setTab] = useState("open");
  const status = TABS.find((t) => t.key === tab)?.status ?? "";
  const [res, reload] = useResource((s) => api.handoffs({ status: status || undefined, limit: 100 }, s), [api, status]);

  return (
    <>
      <PageHeader title="Human handoffs" subtitle="Visitors who asked for a person. Acknowledge a request to claim it, then resolve it when you have followed up." />
      <div className="content pull">
        <Card>
          <div className="tabs" role="tablist" aria-label="Handoff status">
            {TABS.map((t) => (
              <button key={t.key} type="button" role="tab" aria-selected={tab === t.key} onClick={() => setTab(t.key)}>
                {t.label}
              </button>
            ))}
          </div>
          <Async res={res} retry={reload}>
            {(d) =>
              d.items.length === 0 ? (
                <EmptyState title={tab === "open" ? "No pending handoffs" : "Nothing here"}>{tab === "open" ? "When a visitor presses “Talk to a person”, the request shows up here." : "No handoffs with this status."}</EmptyState>
              ) : (
                <>
                  <div className="tbl-wrap">
                    <table className="tbl">
                      <thead>
                        <tr>
                          <th scope="col">Conversation</th>
                          <th scope="col">Reason</th>
                          <th scope="col">Status</th>
                          <th scope="col">Requested</th>
                          <th scope="col">Acknowledged</th>
                          <th scope="col">Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {d.items.map((h) => (
                          <tr key={h.id}>
                            <td data-label="Conversation">
                              <a className="rowlink mono" href={href("conversations", h.conversation_id)}>
                                {shortId(h.conversation_id)}
                              </a>
                            </td>
                            <td data-label="Reason">{h.reason}</td>
                            <td data-label="Status">
                              <StatusBadge status={h.status} />
                            </td>
                            <td data-label="Requested" title={formatDateTime(h.created_at)}>
                              {timeAgo(h.created_at)}
                            </td>
                            <td data-label="Acknowledged">{h.acknowledged_at ? formatDateTime(h.acknowledged_at) : "—"}</td>
                            <td data-label="Action">
                              <HandoffActions h={h} onChanged={reload} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className="help" style={{ marginTop: 12 }}>
                    The API does not report who a handoff is assigned to, so assignee names are not shown. Every acknowledge and resolve is recorded in the audit log with your user.
                  </p>
                </>
              )
            }
          </Async>
        </Card>
      </div>
    </>
  );
}
