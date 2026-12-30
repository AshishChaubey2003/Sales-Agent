import type { ErrorKind } from "./api/client";
import type { VoiceInputState } from "./voice/speechInput";

export function describeError(kind: ErrorKind, retryAfter: number | null = null): string {
  const wait = retryAfter === null ? "" : ` Please try again in ${retryAfter} seconds.`;
  switch (kind) {
    case "network":
      return "We could not reach the server. Check your connection and try again.";
    case "timeout":
      return "The server took too long to answer. You can retry; your message will not be sent twice.";
    case "session_expired":
      return "Your chat session has expired. Start a new chat to continue.";
    case "access_denied":
      return "This chat is not available from here right now.";
    case "not_found":
      return "We could not find this conversation. Start a new chat to continue.";
    case "rate_limited":
      return `You are sending messages too quickly.${wait}`;
    case "busy":
      return `The assistant is still answering your previous message.${wait}`;
    case "conversation_closed":
      return "This conversation has ended. Start a new chat to continue.";
    case "conflict":
      return "That message could not be processed. Please try again.";
    case "invalid":
      return "That message could not be accepted. Please shorten or rephrase it.";
    case "not_configured":
      return "The assistant is not available yet. Please try again later.";
    case "unavailable":
      return "The assistant is temporarily unavailable. Please try again in a moment.";
    case "bad_response":
      return "We received an unexpected answer from the server. Please try again.";
  }
}

export function describeVoice(state: VoiceInputState, heardNothing: boolean): string {
  switch (state) {
    case "requesting":
      return "Waiting for microphone permission. Choose Allow in your browser prompt.";
    case "listening":
      return "Listening… speak now. Press the microphone again to stop.";
    case "processing":
      return "Processing what you said…";
    case "denied":
      return "Microphone access is blocked. Allow it in your browser's site settings, or keep typing.";
    case "unsupported":
      return "Voice input is not supported in this browser (try Chrome or Edge). You can keep typing.";
    case "network":
      return "Speech recognition needs a network connection and could not reach its service. You can type instead.";
    case "error":
      return "Voice input hit a problem. You can try again or type instead.";
    case "idle":
      return heardNothing ? "We did not hear anything. Press the microphone to try again." : "";
  }
}
