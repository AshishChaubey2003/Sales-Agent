import { useId } from "react";
import { describeVoice } from "../messages";
import type { SpeechInput } from "../voice/speechInput";

interface Props {
  draft: string;
  onDraft(text: string): void;
  onSend(): void;
  sending: boolean;
  disabled: boolean;
  voice: SpeechInput;
  /** false: text-only (voice disabled by the site owner), mic and notes hidden. */
  voiceEnabled?: boolean;
  onMic(): void;
}

export function Composer({ draft, onDraft, onSend, sending, disabled, voice, voiceEnabled = true, onMic }: Props) {
  const helpId = useId();
  const active = voice.state === "listening" || voice.state === "requesting";
  const status = describeVoice(voice.state, voice.heardNothing);
  const canSend = !disabled && !sending && draft.trim() !== "";
  return (
    <form
      className="composer"
      onSubmit={(e) => {
        e.preventDefault();
        if (canSend) onSend();
      }}
    >
      {voiceEnabled && (
        <p id={helpId} className={`voice-status ${voice.state}`} role="status" aria-live="polite">
          {status}
        </p>
      )}
      <div className="controls">
        <label htmlFor="draft" className="sr-only">
          Your message
        </label>
        <textarea
          id="draft"
          rows={2}
          maxLength={4000}
          value={draft}
          disabled={disabled}
          placeholder={active ? "Listening… your words appear here" : "Type your message"}
          onChange={(e) => onDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (canSend) onSend();
            }
          }}
        />
        {voiceEnabled && (
        <button
          type="button"
          className={`mic ${active ? "on" : ""}`}
          aria-pressed={active}
          aria-label={active ? "Stop voice input" : "Start voice input"}
          aria-describedby={helpId}
          disabled={disabled || !voice.supported || voice.state === "processing"}
          title={voice.supported ? "Voice input" : "Voice input is not supported in this browser"}
          onClick={onMic}
        >
          {active ? "■" : "🎤"}
        </button>
        )}
        <button type="submit" className="send" disabled={!canSend}>
          {sending ? "Sending…" : "Send"}
        </button>
      </div>
      {voiceEnabled && (
        <p className="hint">
          Voice input uses your browser&apos;s speech service. Support varies (Chrome and Edge work best) and
          audio may be processed by your browser vendor. Check the text before you send it.
        </p>
      )}
    </form>
  );
}
