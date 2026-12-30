import { useEffect, useRef } from "react";
import type { LocalMessage } from "../hooks/useChat";
import { describeError } from "../messages";

interface Props {
  messages: LocalMessage[];
  assistantTyping: boolean;
  disabled: boolean;
  welcome?: string | undefined;
  onRetry(key: string): void;
}

const time = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });

export function MessageList({ messages, assistantTyping, disabled, welcome, onRetry }: Props) {
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [messages, assistantTyping]);

  return (
    <div className="messages" role="log" aria-live="polite" aria-label="Conversation" tabIndex={0}>
      {messages.length === 0 && (
        <p className="empty">
          {welcome ?? "Hi! Ask about our products, prices or opening hours. You can type, or use the microphone."}
        </p>
      )}
      {messages.map((m) => (
        <div key={m.key} className={`row ${m.role}`}>
          <div className={`bubble ${m.role} ${m.state}`}>
            <span className="who">{m.role === "customer" ? "You" : "Assistant"}</span>
            <p>{m.content}</p>
            <span className="meta">
              <time dateTime={m.at.toISOString()}>{time.format(m.at)}</time>
              {m.state === "pending" && " · sending…"}
            </span>
            {m.state === "failed" && (
              <span className="failed" role="alert">
                {describeError(m.failure ?? "network")}{" "}
                <button type="button" onClick={() => onRetry(m.key)} disabled={disabled}>
                  Retry
                </button>
              </span>
            )}
          </div>
        </div>
      ))}
      {assistantTyping && (
        <div className="row assistant">
          <div className="bubble assistant typing" aria-label="Assistant is typing">
            <span className="dots" aria-hidden="true">
              <i />
              <i />
              <i />
            </span>
            <span className="sr-only">Assistant is typing</span>
          </div>
        </div>
      )}
      <div ref={end} />
    </div>
  );
}
