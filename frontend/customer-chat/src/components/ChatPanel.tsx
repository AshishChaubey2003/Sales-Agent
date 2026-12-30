import { useEffect, useMemo, useRef, useState } from "react";
import { ChatApi } from "../api/client";
import type { AppConfig } from "../config";
import { useChat } from "../hooks/useChat";
import { describeError } from "../messages";
import { useSpeechInput } from "../voice/speechInput";
import { useSpeechOutput } from "../voice/speechOutput";
import { Composer } from "./Composer";
import { MessageList } from "./MessageList";

export interface ChatPanelProps {
  config: AppConfig;
  /** Injected in tests; production builds its own ChatApi from `config`. */
  api?: ChatApi;
  title?: string;
  /** Plain text only (rendered as a text node, never as HTML). */
  welcome?: string;
  /** false hides the mic and read-aloud controls (text chat only). */
  voiceEnabled?: boolean;
  /** false while the panel is hidden: stops the microphone and speech. */
  active?: boolean;
  /** Widget: renders a Close button in the header. */
  onClose?: () => void;
  /** Standalone page uses an h1; the widget lives inside someone else's page. */
  standalone?: boolean;
}

/** The whole visitor chat UI. Used unchanged by the standalone page and the widget. */
export function ChatPanel({
  config,
  api,
  title = "Chat with us",
  welcome,
  voiceEnabled = true,
  active = true,
  onClose,
  standalone = false,
}: ChatPanelProps) {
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
    if (voiceEnabled && active) speech.speak(last.content);
  }, [last, speech, voiceEnabled, active]);

  const { stop: stopListening } = voice;
  const { stop: stopSpeaking } = speech;
  useEffect(() => {
    if (!active) {
      stopListening(); // hidden panel: never keep the mic open or keep talking
      stopSpeaking();
    }
  }, [active, stopListening, stopSpeaking]);

  const live = chat.phase === "ready" && chat.status === "active";
  const typing = chat.sending && chat.messages.some((m) => m.state === "pending");
  const Heading = standalone ? "h1" : "h2";
  const voiceUi = { ...voice, supported: voiceEnabled && voice.supported };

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
    const ok = await actions.send(draft);
    if (ok) setDraft("");
  };

  return (
    <div className="shell">
      <header className="top">
        <div>
          <Heading className="title">{title}</Heading>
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
          {voiceEnabled && speech.supported && (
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
          {onClose !== undefined && (
            <button type="button" className="close" aria-label="Close chat window" onClick={onClose}>
              ✕
            </button>
          )}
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
          welcome={welcome}
          onRetry={(key) => void actions.retry(key)}
        />
      )}

      <Composer
        draft={draft}
        onDraft={setDraft}
        onSend={() => void submit()}
        sending={chat.sending}
        disabled={!live}
        voice={voiceUi}
        voiceEnabled={voiceEnabled}
        onMic={onMic}
      />
    </div>
  );
}
