import { useEffect, useState } from "react";
import { ApiError } from "../api/client";
import type { Lead } from "../api/types";
import { Async, Badge, Card, ConfirmDialog, EmptyState, ErrorState, PageHeader } from "../components/ui";
import { formatDateTime, shortId, titleCase } from "../format";
import { useResource } from "../hooks/useResource";
import { href } from "../router";
import { useWorkspace } from "../workspace";

const PAGE = 50;

export function Leads() {
  const { api } = useWorkspace();
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [extra, setExtra] = useState<Lead[]>([]);
  const [more, setMore] = useState<{ busy: boolean; error: ApiError | null; done: boolean }>({ busy: false, error: null, done: false });
  const [first, reload] = useResource((s) => api.leads({ limit: PAGE }, s), [api]);

  useEffect(() => {
     
    setExtra([]);
    setMore({ busy: false, error: null, done: false });
  }, [first]);

  const loadMore = async (loaded: number) => {
    setMore((m) => ({ ...m, busy: true, error: null }));
    try {
      const next = await api.leads({ limit: PAGE, offset: loaded });
      setExtra((e) => [...e, ...next.items]);
      setMore({ busy: false, error: null, done: next.items.length < PAGE });
    } catch (e) {
      setMore((m) => ({ ...m, busy: false, error: e instanceof ApiError ? e : new ApiError("network", 0) }));
    }
  };

  return (
    <>
      <PageHeader title="Leads" subtitle="People who shared contact details in a chat. Contact details are masked in the list; revealing them is logged." />
      <div className="content pull">
        <Card>
          <Async res={first} retry={reload}>
            {(d) => {
              const all = [...d.items, ...extra];
              const statuses = [...new Set(all.map((l) => l.status))].sort();
              const needle = q.trim().toLowerCase();
              const rows = all.filter(
                (l) => (status === "" || l.status === status) && (needle === "" || `${l.id} ${l.name ?? ""} ${l.email ?? ""} ${l.phone ?? ""} ${l.status} ${l.qualification_status}`.toLowerCase().includes(needle)),
              );
              return (
                <>
                  <div className="toolbar" role="search">
                    <label className="field grow">
                      Search loaded leads
                      <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name, email, status…" />
                    </label>
                    <label className="field">
                      Status
                      <select value={status} onChange={(e) => setStatus(e.target.value)}>
                        <option value="">All</option>
                        {statuses.map((s) => (
                          <option key={s} value={s}>
                            {titleCase(s)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <button type="button" className="btn" onClick={reload}>
                      Refresh
                    </button>
                  </div>
                  {all.length === 0 ? (
                    <EmptyState title="No leads yet">A lead is created when a visitor agrees to share contact details in the chat.</EmptyState>
                  ) : rows.length === 0 ? (
                    <EmptyState title="No match">No loaded lead matches the search or filter.</EmptyState>
                  ) : (
                    <div className="tbl-wrap">
                      <table className="tbl">
                        <thead>
                          <tr>
                            <th scope="col">Lead</th>
                            <th scope="col">Name</th>
                            <th scope="col">Email</th>
                            <th scope="col">Phone</th>
                            <th scope="col">Status</th>
                            <th scope="col">Qualification</th>
                            <th scope="col">Captured</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((l) => (
                            <tr key={l.id}>
                              <td data-label="Lead">
                                <a className="rowlink mono" href={href("leads", l.id)}>
                                  {shortId(l.id)}
                                </a>
                              </td>
                              <td data-label="Name">{l.name ?? "—"}</td>
                              <td data-label="Email">{l.email ?? "—"}</td>
                              <td data-label="Phone">{l.phone ?? "—"}</td>
                              <td data-label="Status">
                                <Badge tone="orange">{titleCase(l.status)}</Badge>
                              </td>
                              <td data-label="Qualification">{titleCase(l.qualification_status)}</td>
                              <td data-label="Captured">{formatDateTime(l.created_at)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  <div className="row" style={{ marginTop: 14 }}>
                    <span className="muted">
                      Showing {rows.length} of {all.length} loaded
                    </span>
                    {!more.done && all.length >= PAGE && all.length % PAGE === 0 && (
                      <button type="button" className="btn" disabled={more.busy} onClick={() => void loadMore(all.length)}>
                        {more.busy ? "Loading…" : "Load more"}
                      </button>
                    )}
                  </div>
                  {more.error !== null && <ErrorState error={more.error} compact onRetry={() => void loadMore(all.length)} />}
                </>
              );
            }}
          </Async>
        </Card>
      </div>
    </>
  );
}

export function LeadDetail({ id }: { id: string }) {
  const { api } = useWorkspace();
  // There is no "get one lead (masked)" endpoint: find it in the masked list.
  const [res, reload] = useResource(async (s) => {
    for (let offset = 0; offset < 1000; offset += 100) {
      const p = await api.leads({ limit: 100, offset }, s);
      const hit = p.items.find((l) => l.id === id);
      if (hit !== undefined) return hit;
      if (p.items.length < 100) break;
    }
    throw new ApiError("not_found", 404);
  }, [api, id]);
  const [revealed, setRevealed] = useState<Lead | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);

  const reveal = async () => {
    setBusy(true);
    setErr(null);
    try {
      setRevealed(await api.revealLead(id));
      setConfirm(false);
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError("network", 0));
      setConfirm(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <PageHeader
        title={`Lead ${shortId(id)}`}
        subtitle="Contact details are masked until you reveal them. Each reveal is written to the audit log."
        actions={
          <a className="btn" href={href("leads")}>
            ← All leads
          </a>
        }
      />
      <div className="content pull">
        <Async res={res} retry={reload}>
          {(masked) => {
            const l = revealed ?? masked;
            return (
              <div className="grid two">
                <Card title="Customer details">
                  <dl className="kv">
                    <dt>Name</dt>
                    <dd>{l.name ?? "—"}</dd>
                    <dt>Email</dt>
                    <dd>{l.email ?? "—"}</dd>
                    <dt>Phone</dt>
                    <dd>{l.phone ?? "—"}</dd>
                    <dt>Captured</dt>
                    <dd>{formatDateTime(l.created_at)}</dd>
                  </dl>
                  {l.anonymized && <p className="notice info" style={{ marginTop: 12 }}>This lead was anonymised under the data-retention policy; contact details no longer exist.</p>}
                  <div className="row" style={{ marginTop: 14 }}>
                    {revealed === null && !l.anonymized && (
                      <button type="button" className="btn primary" onClick={() => setConfirm(true)}>
                        Reveal contact details
                      </button>
                    )}
                    {revealed !== null && (
                      <button type="button" className="btn" onClick={() => setRevealed(null)}>
                        Hide details
                      </button>
                    )}
                  </div>
                  {err !== null && (
                    <div style={{ marginTop: 12 }}>
                      <ErrorState error={err} compact />
                      {err.kind === "forbidden" && <p className="help">Revealing needs the “manage leads” permission.</p>}
                    </div>
                  )}
                </Card>
                <div className="stack">
                  <Card title="Status">
                    <dl className="kv">
                      <dt>Lead status</dt>
                      <dd>
                        <Badge tone="orange">{titleCase(l.status)}</Badge>
                      </dd>
                      <dt>Qualification</dt>
                      <dd>{titleCase(l.qualification_status)}</dd>
                    </dl>
                  </Card>
                  <Card title="Associated conversation">
                    <p>
                      <a className="mono" href={href("conversations", l.conversation_id)}>
                        {shortId(l.conversation_id)}
                      </a>{" "}
                      — read the chat that produced this lead.
                    </p>
                  </Card>
                </div>
                {confirm && (
                  <ConfirmDialog title="Reveal contact details?" confirmLabel="Reveal" busy={busy} onConfirm={() => void reveal()} onCancel={() => setConfirm(false)}>
                    <p>This shows the visitor's full name, email and phone. The reveal is recorded in the audit log under your account.</p>
                  </ConfirmDialog>
                )}
              </div>
            );
          }}
        </Async>
      </div>
    </>
  );
}
