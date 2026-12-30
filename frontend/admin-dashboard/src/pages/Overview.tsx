import type { Conversation } from "../api/types";
import { Async, Badge, Card, EmptyState, ErrorState, Loading, PageHeader, Stat, StatusBadge } from "../components/ui";
import { shortId, timeAgo } from "../format";
import { useResource } from "../hooks/useResource";
import { href } from "../router";
import { useWorkspace } from "../workspace";

const DAYS = 14;
const PAGE = 100;

/** Conversations started per local day for the last 14 days, from rows already loaded. */
export function dailyCounts(items: Conversation[], now: Date = new Date()): { label: string; key: string; count: number }[] {
  const days: { label: string; key: string; count: number }[] = [];
  for (let i = DAYS - 1; i >= 0; i--) {
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - i);
    days.push({ label: `${d.getDate()}/${d.getMonth() + 1}`, key: d.toDateString(), count: 0 });
  }
  for (const c of items) {
    const t = new Date(c.started_at);
    if (Number.isNaN(t.getTime())) continue;
    const slot = days.find((d) => d.key === t.toDateString());
    if (slot) slot.count += 1;
  }
  return days;
}

export function Overview() {
  const { api } = useWorkspace();
  const [stats, reloadStats] = useResource((s) => api.stats(s), [api]);
  const [convs, reloadConvs] = useResource((s) => api.conversations({ limit: PAGE }, s), [api]);
  const [handoffs, reloadHandoffs] = useResource((s) => api.handoffs({ status: "open", limit: 5 }, s), [api]);

  return (
    <>
      <PageHeader title="Overview" subtitle="How your sales assistant is doing across all website visitors. Every number comes from the live API." />
      <div className="content pull stack">
        {stats.state === "loading" && (
          <Card>
            <Loading label="Loading metrics…" />
          </Card>
        )}
        {stats.state === "error" && (
          <Card>
            <ErrorState error={stats.error} onRetry={reloadStats} />
          </Card>
        )}
        {stats.state === "ready" && (
          <>
            <div className="grid kpis" aria-label="Key metrics">
              <Stat label="Total conversations" value={stats.data.conversations_total} hint={`${stats.data.conversations_last_7_days} started in the last 7 days`} tone="accent" />
              <Stat label="Active conversations" value={stats.data.conversations_active} hint="Currently handled by the AI assistant" tone="accent" />
              <Stat label="Total leads" value={stats.data.leads_total} hint={`${stats.data.leads_last_7_days} captured in the last 7 days`} tone="accent" />
              <Stat label="Pending human handoffs" value={stats.data.handoffs_open} hint="Visitors waiting for a person" tone={stats.data.handoffs_open > 0 ? "alert" : "accent"} />
            </div>
            <div className="grid three">
              <Stat label="Messages exchanged" value={stats.data.messages_total} hint="Customer and assistant messages combined" />
              <Stat label="Handed to a person" value={stats.data.conversations_handed_off} hint="Conversations now handled by your team" />
              <div className="card">
                <div className="stat">
                  <span className="label">AI usage</span>
                  <span className="hint">Token and cost usage are not reported by the API yet. Message volume is shown instead.</span>
                </div>
              </div>
            </div>
          </>
        )}

        <div className="grid two">
          <Card title="Conversation trend" sub="Conversations started per day, last 14 days">
            <Async res={convs} retry={reloadConvs} compact>
              {(d) => {
                const counts = dailyCounts(d.items);
                const max = Math.max(1, ...counts.map((c) => c.count));
                const total = counts.reduce((n, c) => n + c.count, 0);
                const partial = d.items.length >= PAGE;
                return (
                  <>
                    {d.items.length === 0 ? (
                      <EmptyState title="No conversations yet">They will appear here once visitors start chatting.</EmptyState>
                    ) : (
                      <figure style={{ margin: 0 }}>
                        <div className="bars" role="img" aria-label={`Conversations per day, last 14 days: ${counts.map((c) => `${c.label} ${c.count}`).join(", ")}`}>
                          {counts.map((c) => (
                            <div className="bar" key={c.key} title={`${c.label}: ${c.count}`}>
                              <b style={{ fontSize: 11, color: "var(--ink)" }}>{c.count}</b>
                              <i className={c.count === 0 ? "zero" : ""} style={{ height: `${Math.max(3, Math.round((c.count / max) * 96))}px` }} />
                              <span>{c.label}</span>
                            </div>
                          ))}
                        </div>
                        <figcaption className="help" style={{ marginTop: 8 }}>
                          {total} in this window.{partial ? ` Based on the latest ${PAGE} conversations only; older ones are not counted.` : ""}
                        </figcaption>
                      </figure>
                    )}
                  </>
                );
              }}
            </Async>
          </Card>

          <Card title="Needs a person" sub="Open handoffs, newest first">
            <Async res={handoffs} retry={reloadHandoffs} compact>
              {(d) =>
                d.items.length === 0 ? (
                  <EmptyState title="Nothing waiting">No visitors are waiting for a person right now.</EmptyState>
                ) : (
                  <ul className="feed">
                    {d.items.map((h) => (
                      <li key={h.id}>
                        <span>
                          <a href={href("conversations", h.conversation_id)} className="mono">
                            {shortId(h.conversation_id)}
                          </a>{" "}
                          <span className="muted">{h.reason}</span>
                        </span>
                        <span className="muted">{timeAgo(h.created_at)}</span>
                      </li>
                    ))}
                  </ul>
                )
              }
            </Async>
            <p style={{ marginTop: 10 }}>
              <a href={href("handoffs")}>Open the handoff queue →</a>
            </p>
          </Card>
        </div>

        <Card title="Recent activity" sub="Conversations with the most recent messages">
          <Async res={convs} retry={reloadConvs} compact>
            {(d) => {
              const recent = [...d.items].sort((a, b) => b.last_activity_at.localeCompare(a.last_activity_at)).slice(0, 8);
              return recent.length === 0 ? (
                <EmptyState title="No activity yet" />
              ) : (
                <ul className="feed">
                  {recent.map((c) => (
                    <li key={c.id}>
                      <span>
                        <a className="mono" href={href("conversations", c.id)}>
                          {shortId(c.id)}
                        </a>{" "}
                        <Badge>{c.channel}</Badge> <span className="muted">{c.message_count} messages · stage {c.stage}</span>
                      </span>
                      <span className="row">
                        <StatusBadge status={c.status} />
                        <span className="muted">{timeAgo(c.last_activity_at)}</span>
                      </span>
                    </li>
                  ))}
                </ul>
              );
            }}
          </Async>
        </Card>
        <div>
          <button
            type="button"
            className="btn"
            onClick={() => {
              reloadStats();
              reloadConvs();
              reloadHandoffs();
            }}
          >
            Refresh
          </button>
        </div>
      </div>
    </>
  );
}
