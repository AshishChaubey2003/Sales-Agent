import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, type ChatApi, type ErrorKind } from "../api/client";

export type ConversationStatus = "active" | "closed" | "handed_off";
export type Phase = "starting" | "ready" | "start_failed" | "expired";

export interface LocalMessage {
  key: string;
  role: "customer" | "assistant";
  content: string;
  at: Date;
  state: "sent" | "pending" | "failed";
  clientMessageId?: string;
  failure?: ErrorKind;
}

export interface ChatState {
  phase: Phase;
  startError: ErrorKind | null;
  conversationId: string | null;
  status: ConversationStatus;
  messages: LocalMessage[];
  sending: boolean;
  /** Last action failure that is not tied to one message (handoff, close). */
  notice: { kind: ErrorKind; retryAfterSeconds: number | null } | null;
  busyAction: "handoff" | "close" | null;
}

export interface ChatActions {
  send(text: string): Promise<boolean>;
  retry(key: string): Promise<void>;
  requestHandoff(): Promise<void>;
  close(): Promise<void>;
  startNew(): Promise<void>;
  dismissNotice(): void;
}

const newId = () => crypto.randomUUID();

function asStatus(value: string): ConversationStatus {
  return value === "closed" || value === "handed_off" ? value : "active";
}

const INITIAL: ChatState = {
  phase: "starting",
  startError: null,
  conversationId: null,
  status: "active",
  messages: [],
  sending: false,
  notice: null,
  busyAction: null,
};

export function useChat(api: ChatApi): [ChatState, ChatActions] {
  const [state, setState] = useState<ChatState>(INITIAL);
  const sendingRef = useRef(false);
  const generation = useRef(0); // ignores results that arrive after startNew/unmount
  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  });

  const patch = useCallback((change: Partial<ChatState>) => setState((s) => ({ ...s, ...change })), []);

  const markExpired = useCallback(() => {
    api.clearToken();
    patch({ phase: "expired", sending: false, busyAction: null });
  }, [api, patch]);

  const run = useCallback(async () => {
    const mine = ++generation.current;
    sendingRef.current = false;
    try {
      await api.startSession();
      const conversation = await api.createConversation();
      if (mine !== generation.current) return;
      setState({
        ...INITIAL,
        phase: "ready",
        conversationId: conversation.id,
        status: asStatus(conversation.status),
      });
    } catch (error) {
      if (mine !== generation.current) return;
      const kind = error instanceof ApiError ? error.kind : "network";
      setState({ ...INITIAL, phase: "start_failed", startError: kind });
    }
  }, [api]);

  const begin = useCallback(async () => {
    setState({ ...INITIAL });
    await run();
  }, [run]);

  useEffect(() => {
    // Mount-time session bootstrap: state is only set after the awaited network calls.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void run();
    return () => {
      generation.current += 1;
    };
  }, [run]);

  const deliver = useCallback(
    async (key: string, clientMessageId: string, text: string) => {
      const conversationId = stateRef.current.conversationId;
      if (conversationId === null) return false;
      const mine = generation.current;
      try {
        const result = await api.sendMessage(conversationId, clientMessageId, text);
        if (mine !== generation.current) return false;
        setState((s) => {
          const known = new Set(s.messages.map((m) => m.key));
          const reply: LocalMessage = {
            key: `a-${result.assistantSeq}`,
            role: "assistant",
            content: result.reply,
            at: new Date(),
            state: "sent",
          };
          return {
            ...s,
            messages: [
              ...s.messages.map((m) => (m.key === key ? { ...m, state: "sent" as const, failure: undefined } : m)),
              ...(known.has(reply.key) ? [] : [reply]),
            ],
            sending: false,
            notice: null,
          };
        });
        return true;
      } catch (error) {
        if (mine !== generation.current) return false;
        const apiError = error instanceof ApiError ? error : new ApiError("network");
        if (apiError.kind === "session_expired") {
          markExpired();
          return false;
        }
        setState((s) => ({
          ...s,
          status: apiError.kind === "conversation_closed" ? "closed" : s.status,
          messages: s.messages.map((m) =>
            m.key === key ? { ...m, state: "failed" as const, failure: apiError.kind } : m,
          ),
          sending: false,
          notice:
            apiError.kind === "rate_limited" || apiError.kind === "busy"
              ? { kind: apiError.kind, retryAfterSeconds: apiError.retryAfterSeconds }
              : null,
        }));
        return false;
      } finally {
        sendingRef.current = false;
      }
    },
    [api, markExpired],
  );

  const send = useCallback(
    async (raw: string) => {
      const text = raw.trim();
      const s = stateRef.current;
      if (text === "" || sendingRef.current || s.phase !== "ready" || s.status !== "active") return false;
      sendingRef.current = true; // synchronous guard: a double click cannot pass twice
      const key = `c-${newId()}`;
      const clientMessageId = newId();
      setState((cur) => ({
        ...cur,
        sending: true,
        notice: null,
        messages: [
          ...cur.messages,
          { key, role: "customer", content: text, at: new Date(), state: "pending", clientMessageId },
        ],
      }));
      return deliver(key, clientMessageId, text);
    },
    [deliver],
  );

  const retry = useCallback(
    async (key: string) => {
      const target = stateRef.current.messages.find((m) => m.key === key);
      if (target === undefined || target.state !== "failed" || target.clientMessageId === undefined) return;
      if (sendingRef.current) return;
      sendingRef.current = true;
      setState((cur) => ({
        ...cur,
        sending: true,
        notice: null,
        messages: cur.messages.map((m) => (m.key === key ? { ...m, state: "pending" as const } : m)),
      }));
      // Same client_message_id: the backend replays the stored answer if the first
      // attempt actually completed, so a retry can never double-send.
      await deliver(key, target.clientMessageId, target.content);
    },
    [deliver],
  );

  const act = useCallback(
    async (action: "handoff" | "close") => {
      const s = stateRef.current;
      if (s.conversationId === null || s.busyAction !== null || sendingRef.current || s.status !== "active") return;
      const mine = generation.current;
      patch({ busyAction: action, notice: null });
      try {
        const updated =
          action === "handoff"
            ? await api.requestHandoff(s.conversationId)
            : await api.closeConversation(s.conversationId);
        if (mine !== generation.current) return;
        patch({ status: asStatus(updated.status), busyAction: null });
      } catch (error) {
        if (mine !== generation.current) return;
        const apiError = error instanceof ApiError ? error : new ApiError("network");
        if (apiError.kind === "session_expired") {
          markExpired();
          return;
        }
        patch({
          busyAction: null,
          status: apiError.kind === "conversation_closed" ? "closed" : s.status,
          notice: { kind: apiError.kind, retryAfterSeconds: apiError.retryAfterSeconds },
        });
      }
    },
    [api, markExpired, patch],
  );

  const actions: ChatActions = {
    send,
    retry,
    requestHandoff: () => act("handoff"),
    close: () => act("close"),
    startNew: begin,
    dismissNotice: () => patch({ notice: null }),
  };
  return [state, actions];
}
