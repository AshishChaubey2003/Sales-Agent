import { useMemo, useState } from "react";
import { ApiError } from "../api/client";
import type { Conversation, Handoff, Lead, StaffMessage } from "../api/types";
import { Async, Badge, Card, EmptyState, ErrorState, handlingLabel, Loading, PageHeader, StatusBadge } from "../components/ui";
import { formatDateTime, shortId, timeAgo, titleCase } from "../format";
import { useResource } from "../hooks/useResource";
import { href } from "../router";
import { useWorkspace } from "../workspace";
import { HandoffActions } from "./Handoffs";
import { useEffect } from "react";

const PAGE = 50;

/** Lead lookup by conversation id (masked contact data only). Missing permission just means no names. */
export function useLeadsByConversation(): Map<string, Lead> {
  const { api } = useWorkspace();
  const [res] = useResource((s) => api.leads({ limit: 100 }, s), [api]);
  return useMemo(() => {
    const m = new Map<string, Lead>();
    if (res.state === "ready") for (const l of res.data.items) m.set(l.conversation_id, l);
    return m;
  }, [res]);
}

export function customerLabel(lead: Lead | undefined): string {
  if (lead === undefined) return "Anonymous visitor";
  return lead.name ?? lead.email ?? lead.phone ?? "Lead (no contact)";
}

export function Conversations() {
  const { api } = useWorkspace();
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [extra, setExtra] = useState<Conversation[]>([]);
  const [more, setMore] = useState<{ busy: boolean; error: ApiError | null; done: boolean }>({ busy: false, error: null, done: false });
  const [first, reload] = useResource((s) => api.conversations({ status: status || undefined, limit: PAGE }, s), [api, status]);
  const leads = useLeadsByConversation();

  useEffect(() => {
     
    setExtra([]);
    setMore({ busy: false, error: null, done: false });
  }, [first]);

  const loadMore = async (loaded: number) => {
    setMore((m) => ({ ...m, busy: true, error: null }));
    try {
      const next = await api.conversations({ status: status || undefined, limit: PAGE, offset: loaded });
      setExtra((e) => [...e, ...next.items]);
      setMore({ busy: false, error: null, done: next.items.length < PAGE });
    } catch (e) {
      setMore((m) => ({ ...m, busy: false, error: e instanceof ApiError ? e : new ApiError("network", 0) }));
    }
  };

  return (
    <>
      <PageHeader title="Conversations" subtitle="Every chat your visitors have had with the assistant, newest first." />
      <div className="content pull">
        <Card>
          <div className="toolbar" role="search">
            <label className="field grow">
              Search loaded conversations
              <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Conversation id, customer or stage" />
            </label>
            <label className="field">
              Status
              <select value={status} onChange={(e) => setStatus(e.target.value)}>
                <option value="">All</option>
                <option value="active">Active (AI)</option>
                <option value="handed_off">Handed off (human)</option>
                <option value="closed">Closed</option>
              </select>
            </label>
            <button type="button" className="btn" onClick={reload}>
              Refresh
            </button>
          </div>
          <Async res={first} retry={reload}>
            {(d) => {
              const all = [...d.items, ...extra];
              const needle = q.trim().toLowerCase();
              const rows = needle
                ? all.filter((c) => `${c.id} ${c.stage} ${c.channel} ${customerLabel(leads.get(c.id))}`.toLowerCase().includes(needle))
                : all;
              if (all.length === 0) {
                return <EmptyState title={status ? "No conversations with this status" : "No conversations yet"}>Conversations appear here as soon as a visitor opens the widget and writes.</EmptyState>;
              }
              return (
                <>
                  {rows.length === 0 ? (
                    <EmptyState title="No match">Nothing in the {all.length} loaded conversations matches “{q}”. Search only covers what is loaded; use “Load more” for older ones.</EmptyState>
                  ) : (
                    <div className="tbl-wrap">
                      <table className="tbl">
                        <thead>
                          <tr>
                            <th scope="col">Conversation</th>
                            <th scope="col">Customer</th>
                            <th scope="col">Handled by</th>
                            <th scope="col">Status</th>
                            <th scope="col">Messages</th>
                            <th scope="col">Last activity</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((c) => (
                            <tr key={c.id}>
                              <td data-label="Conversation">
                                <a className="rowlink mono" href={href("conversations", c.id)}>
                                  {shortId(c.id)}
                                </a>{" "}
                                <Badge>{c.channel}</Badge>
                              </td>
                              <td data-label="Customer">{customerLabel(leads.get(c.id))}</td>
                              <td data-label="Handled by">{handlingLabel(c.status)}</td>
                              <td data-label="Status">
                                <StatusBadge status={c.status} />
                              </td>
                              <td data-label="Messages">{c.message_count}</td>
                              <td data-label="Last activity" title={formatDateTime(c.last_activity_at)}>
                                {timeAgo(c.last_activity_at)}
                              </td>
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

function Bubble({ m }: { m: StaffMessage }) {
  const role = m.role === "customer" ? "customer" : "assistant";
  return (
    <div className={`msg ${role} ${m.content === null ? "redacted" : ""}`}>
      <span className="who">{m.role === "customer" ? "Customer" : m.role === "assistant" ? "AI assistant" : titleCase(m.role)}</span>
      {m.content ?? "Content hidden: your role can see this conversation's metadata only."}
    </div>
  );
}

export function ConversationDetail({ id }: { id: string }) {
  const { api } = useWorkspace();
  const [detail, reload] = useResource((s) => api.conversation(id, { limit: 100 }, s), [api, id]);
  const [older, setOlder] = useState<StaffMessage[]>([]);
  const [olderState, setOlderState] = useState<{ busy: boolean; error: ApiError | null; done: boolean }>({ busy: false, error: null, done: false });
  const leads = useLeadsByConversation();
  const [handoffs, reloadHandoffs] = useResource((s) => api.handoffs({ limit: 100 }, s), [api]);
  const handoff: Handoff | undefined = handoffs.state === "ready" ? handoffs.data.items.find((h) => h.conversation_id === id && h.status !== "resolved") ?? handoffs.data.items.find((h) => h.conversation_id === id) : undefined;
  const lead = leads.get(id);

  useEffect(() => {
     
    setOlder([]);
    setOlderState({ busy: false, error: null, done: false });
  }, [id]);

  return (
    <>
      <PageHeader
        title={`Conversation ${shortId(id)}`}
        subtitle="Full transcript, who is handling it and any linked lead or handoff."
        actions={
          <a className="btn" href={href("conversations")}>
            ← All conversations
          </a>
        }
      />
      <div className="content pull">
        <Async res={detail} retry={reload}>
          {(d) => {
            const c = d.conversation;
            const msgs = [...older, ...d.messages].sort((a, b) => a.seq - b.seq);
            const firstSeq = msgs[0]?.seq ?? 1;
            const hasOlder = !olderState.done && firstSeq > 1;
            const loadOlder = async () => {
              setOlderState((s) => ({ ...s, busy: true, error: null }));
              try {
                const r = await api.conversation(id, { beforeSeq: firstSeq, limit: 100 });
                setOlder((o) => [...r.messages, ...o]);
                setOlderState({ busy: false, error: null, done: r.messages.length === 0 });
              } catch (e) {
                setOlderState((s) => ({ ...s, busy: false, error: e instanceof ApiError ? e : new ApiError("network", 0) }));
              }
            };
            return (
              <div className="grid two">
                <Card title="Transcript" sub={`${c.message_count} messages · started ${formatDateTime(c.started_at)}`}>
                  {d.redacted && (
                    <div className="notice info" role="note" style={{ marginBottom: 12 }}>
                      Your role can see this conversation's details but not the message text.
                    </div>
                  )}
                  {hasOlder && (
                    <div style={{ marginBottom: 12 }}>
                      <button type="button" className="btn small" disabled={olderState.busy} onClick={() => void loadOlder()}>
                        {olderState.busy ? "Loading…" : "Load earlier messages"}
                      </button>
                    </div>
                  )}
                  {olderState.error !== null && <ErrorState error={olderState.error} compact onRetry={() => void loadOlder()} />}
                  {msgs.length === 0 ? (
                    <EmptyState title="No messages yet" />
                  ) : (
                    <div className="transcript" role="log" aria-label="Conversation transcript">
                      {msgs.map((m) => (
                        <Bubble key={m.seq} m={m} />
                      ))}
                    </div>
                  )}
                </Card>
                <div className="stack">
                  <Card title="Handling">
                    <dl className="kv">
                      <dt>Status</dt>
                      <dd>
                        <StatusBadge status={c.status} />
                      </dd>
                      <dt>Handled by</dt>
                      <dd>{handlingLabel(c.status)}</dd>
                      <dt>Stage</dt>
                      <dd>{titleCase(c.stage)}</dd>
                      <dt>Channel</dt>
                      <dd>{c.channel}</dd>
                      <dt>Last activity</dt>
                      <dd>{formatDateTime(c.last_activity_at)}</dd>
                      {c.ended_at !== null && (
                        <>
                          <dt>Ended</dt>
                          <dd>{formatDateTime(c.ended_at)}</dd>
                        </>
                      )}
                    </dl>
                  </Card>
                  <Card title="Customer">
                    {lead === undefined ? (
                      <p className="muted">No lead has been captured from this conversation, so no contact details exist.</p>
                    ) : (
                      <>
                        <dl className="kv">
                          <dt>Name</dt>
                          <dd>{lead.name ?? "—"}</dd>
                          <dt>Email</dt>
                          <dd>{lead.email ?? "—"}</dd>
                          <dt>Phone</dt>
                          <dd>{lead.phone ?? "—"}</dd>
                          <dt>Lead status</dt>
                          <dd>{titleCase(lead.status)}</dd>
                        </dl>
                        <p style={{ marginTop: 10 }}>
                          <a href={href("leads", lead.id)}>Open lead →</a>
                        </p>
                      </>
                    )}
                  </Card>
                  <Card title="Human handoff">
                    {handoffs.state === "loading" && <Loading />}
                    {handoffs.state === "error" && <ErrorState error={handoffs.error} compact onRetry={reloadHandoffs} />}
                    {handoffs.state === "ready" &&
                      (handoff === undefined ? (
                        <p className="muted">The visitor has not asked for a person.</p>
                      ) : (
                        <>
                          <p>
                            <StatusBadge status={handoff.status} /> <span className="muted">requested {timeAgo(handoff.created_at)}</span>
                          </p>
                          <p className="help" style={{ margin: "8px 0" }}>
                            Reason: {handoff.reason}
                          </p>
                          <HandoffActions h={handoff} onChanged={() => reloadHandoffs()} />
                        </>
                      ))}
                    <p className="help" style={{ marginTop: 10 }}>
                      Replying to the visitor from this dashboard is not supported by the API yet. Contact the visitor through the details on their lead.
                    </p>
                  </Card>
                </div>
              </div>
            );
          }}
        </Async>
      </div>
    </>
  );
}
