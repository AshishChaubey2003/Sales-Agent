import { useEffect, useMemo, useRef, useState } from "react";
import { ChatApi } from "./api/client";
import { Composer } from "./components/Composer";
import { MessageList } from "./components/MessageList";
import { readConfig, type AppConfig } from "./config";
import { useChat } from "./hooks/useChat";
import { describeError } from "./messages";
import { useSpeechInput } from "./voice/speechInput";
import { useSpeechOutput } from "./voice/speechOutput";

export function ConfigProblems({ problems }: { problems: string[] }) {
  return (
    <main className="shell">
      <h1>Chat is not configured</h1>
      <ul>
        {problems.map((p) => (
          <li key={p}>{p}</li>
        ))}
      </ul>
      <p>Copy .env.example to .env.local and set the public values.</p>
    </main>
  );
}

export function App({ config, api }: { config: AppConfig; api?: ChatApi }) {
  const client = useMemo(() => api ?? new ChatApi(config), [api, config]);
  const [chat, actions] = useChat(client);
  const [draft, setDraft] = useState("");
  const base = useRef("");
  const speech = useSpeechOutput(config.voiceLang);
  const voice = useSpeechInput(config.voiceLang, (text) => {
    // Editable: the transcript lands in the textbox, it is never sent automatically.
    setDraft((base.current ? `${base.current} ` : "") + text);
  });

  const spoken = useRef<string | null>(null);
  const last = chat.messages[chat.messages.length - 1];
  useEffect(() => {
    if (last === undefined || last.role !== "assistant" || spoken.current === last.key) return;
    spoken.current = last.key;
    speech.speak(last.content);
  }, [last, speech]);

  const live = chat.phase === "ready" && chat.status === "active";
  const typing = chat.sending && chat.messages.some((m) => m.state === "pending");

  const onMic = () => {
    if (voice.state === "listening" || voice.state === "requesting") {
      voice.stop();
      return;
    }
    speech.stop(); // do not listen to our own voice
    base.current = draft.trim();
    voice.start();
  };

  const submit = async () => {
    if (voice.state === "listening" || voice.state === "requesting") voice.stop();
    const text = draft;
    const ok = await actions.send(text);
    if (ok) setDraft("");
  };

  return (
    <main className="shell">
      <header className="top">
        <div>
          <h1>Chat with us</h1>
          <p className="sub">
            {chat.phase === "starting" && "Connecting…"}
            {chat.phase === "ready" && chat.status === "active" && "Online"}
            {chat.phase === "ready" && chat.status === "handed_off" && "Passed to our team"}
            {chat.phase === "ready" && chat.status === "closed" && "Chat ended"}
            {chat.phase === "expired" && "Session expired"}
            {chat.phase === "start_failed" && "Unavailable"}
          </p>
        </div>
        <div className="tools">
          {speech.supported && (
            <label className="toggle">
              <input
                type="checkbox"
                checked={speech.enabled}
                onChange={(e) => speech.setEnabled(e.target.checked)}
              />
              Read replies aloud
            </label>
          )}
          {speech.speaking && (
            <button type="button" onClick={speech.stop}>
              Stop speaking
            </button>
          )}
          <button
            type="button"
            onClick={() => void actions.requestHandoff()}
            disabled={!live || chat.busyAction !== null || chat.sending}
          >
            {chat.busyAction === "handoff" ? "Requesting…" : "Talk to a person"}
          </button>
          <button
            type="button"
            onClick={() => void actions.close()}
            disabled={!live || chat.busyAction !== null || chat.sending}
          >
            End chat
          </button>
        </div>
      </header>

      {chat.notice !== null && (
        <div className="banner" role="alert">
          {describeError(chat.notice.kind, chat.notice.retryAfterSeconds)}{" "}
          <button type="button" onClick={actions.dismissNotice}>
            Dismiss
          </button>
        </div>
      )}
      {chat.phase === "start_failed" && (
        <div className="banner" role="alert">
          {describeError(chat.startError ?? "network")}{" "}
          <button type="button" onClick={() => void actions.startNew()}>
            Try again
          </button>
        </div>
      )}
      {chat.phase === "expired" && (
        <div className="banner" role="alert">
          {describeError("session_expired")}{" "}
          <button type="button" onClick={() => void actions.startNew()}>
            Start new chat
          </button>
        </div>
      )}
      {chat.phase === "ready" && chat.status === "handed_off" && (
        <div className="banner info" role="status">
          Your request was passed to our team. This assistant will not reply further in this chat.
        </div>
      )}
      {chat.phase === "ready" && chat.status === "closed" && (
        <div className="banner info" role="status">
          This chat has ended.{" "}
          <button type="button" onClick={() => void actions.startNew()}>
            Start new chat
          </button>
        </div>
      )}

      {chat.phase === "starting" ? (
        <p className="loading" role="status">
          Connecting to the assistant…
        </p>
      ) : (
        <MessageList
          messages={chat.messages}
          assistantTyping={typing}
          disabled={chat.sending}
          onRetry={(key) => void actions.retry(key)}
        />
      )}

      <Composer
        draft={draft}
        onDraft={setDraft}
        onSend={() => void submit()}
        sending={chat.sending}
        disabled={!live}
        voice={voice}
        onMic={onMic}
      />
    </main>
  );
}

export function Root() {
  const result = useMemo(() => readConfig(import.meta.env as Record<string, string | undefined>), []);
  if (!result.ok) return <ConfigProblems problems={result.problems} />;
  return <App config={result.config} />;
}
