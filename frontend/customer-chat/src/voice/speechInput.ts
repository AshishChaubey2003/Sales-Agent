import { useCallback, useEffect, useRef, useState } from "react";

/** Minimal typings: SpeechRecognition is not in lib.dom for all TS versions. */
interface RecognitionAlternative {
  transcript: string;
}
interface RecognitionResult {
  isFinal: boolean;
  0: RecognitionAlternative;
  length: number;
}
interface RecognitionEvent {
  resultIndex: number;
  results: ArrayLike<RecognitionResult>;
}
interface RecognitionErrorEvent {
  error: string;
}
export interface RecognitionLike {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  onstart: (() => void) | null;
  onaudiostart: (() => void) | null;
  onresult: ((event: RecognitionEvent) => void) | null;
  onerror: ((event: RecognitionErrorEvent) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}
type RecognitionCtor = new () => RecognitionLike;

export function getRecognitionCtor(win: Window = window): RecognitionCtor | null {
  const w = win as unknown as {
    SpeechRecognition?: RecognitionCtor;
    webkitSpeechRecognition?: RecognitionCtor;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export type VoiceInputState =
  | "idle"
  | "requesting" // start() called; the browser may be showing its permission prompt
  | "listening"
  | "processing" // stopped, waiting for the final transcript
  | "denied"
  | "unsupported"
  | "network"
  | "error";

export function mapRecognitionError(code: string): VoiceInputState | "ignore" {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      return "denied";
    case "network":
      return "network";
    case "aborted":
    case "no-speech":
      return "ignore";
    default:
      return "error";
  }
}

export interface SpeechInput {
  state: VoiceInputState;
  supported: boolean;
  /** Only call from a user gesture (a click): that is what triggers the mic prompt. */
  start(): void;
  stop(): void;
  /** True after a "no speech detected" end so the UI can say so. */
  heardNothing: boolean;
}

export function useSpeechInput(
  lang: string,
  onTranscript: (text: string, isFinal: boolean) => void,
): SpeechInput {
  const ctor = getRecognitionCtor();
  const [state, setState] = useState<VoiceInputState>(ctor === null ? "unsupported" : "idle");
  const [heardNothing, setHeardNothing] = useState(false);
  const recognition = useRef<RecognitionLike | null>(null);
  const failed = useRef(false);
  const gotText = useRef(false);
  const callback = useRef(onTranscript);
  useEffect(() => {
    callback.current = onTranscript;
  });

  const detach = useCallback(() => {
    const r = recognition.current;
    recognition.current = null;
    if (r === null) return;
    r.onstart = r.onaudiostart = r.onresult = r.onerror = r.onend = null;
    try {
      r.abort();
    } catch {
      /* already stopped */
    }
  }, []);

  useEffect(() => detach, [detach]); // unmount: stop the mic, drop listeners

  const start = useCallback(() => {
    const Ctor = getRecognitionCtor();
    if (Ctor === null) {
      setState("unsupported");
      return;
    }
    if (recognition.current !== null) return; // already running: no double start
    failed.current = false;
    gotText.current = false;
    setHeardNothing(false);
    const r = new Ctor();
    r.lang = lang;
    r.continuous = false;
    r.interimResults = true;
    r.maxAlternatives = 1;
    r.onstart = () => setState("requesting");
    r.onaudiostart = () => setState("listening");
    r.onresult = (event) => {
      let text = "";
      let final = false;
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const result = event.results[i];
        if (result === undefined) continue;
        text += result[0].transcript;
        final = final || result.isFinal;
      }
      if (text.trim() !== "") {
        gotText.current = true;
        callback.current(text, final);
      }
      if (final) setState("processing");
    };
    r.onerror = (event) => {
      const mapped = mapRecognitionError(event.error);
      if (mapped === "ignore") return;
      failed.current = true;
      setState(mapped);
    };
    r.onend = () => {
      recognition.current = null;
      if (!failed.current && !gotText.current) setHeardNothing(true);
      setState((s) => (failed.current || s === "denied" ? s : "idle"));
    };
    recognition.current = r;
    setState("requesting");
    try {
      r.start();
    } catch {
      recognition.current = null;
      setState("error");
    }
  }, [lang]);

  const stop = useCallback(() => {
    const r = recognition.current;
    if (r === null) return;
    setState("processing");
    try {
      r.stop();
    } catch {
      detach();
      setState("idle");
    }
  }, [detach]);

  return { state, supported: ctor !== null, start, stop, heardNothing };
}
