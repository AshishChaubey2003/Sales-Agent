import { useCallback, useEffect, useRef, useState } from "react";

export interface SpeechOutput {
  supported: boolean;
  speaking: boolean;
  /** Reply read-aloud is OFF until the user turns it on. */
  enabled: boolean;
  setEnabled(on: boolean): void;
  /** Speaks only when enabled. */
  speak(text: string): void;
  stop(): void;
}

export function useSpeechOutput(lang: string): SpeechOutput {
  const supported = typeof window !== "undefined" && "speechSynthesis" in window;
  const [enabled, setEnabledState] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const enabledRef = useRef(false);

  const stop = useCallback(() => {
    window.speechSynthesis?.cancel();
    setSpeaking(false);
  }, []);

  useEffect(
    () => () => {
      window.speechSynthesis?.cancel(); // unmount: never keep talking
    },
    [],
  );

  const setEnabled = useCallback(
    (on: boolean) => {
      enabledRef.current = on;
      setEnabledState(on);
      if (!on) stop();
    },
    [stop],
  );

  const speak = useCallback(
    (text: string) => {
      if (!supported || !enabledRef.current || text.trim() === "") return;
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.lang = lang;
      utterance.onstart = () => setSpeaking(true);
      utterance.onend = () => setSpeaking(false);
      utterance.onerror = () => setSpeaking(false);
      window.speechSynthesis.speak(utterance);
    },
    [lang, supported],
  );

  return { supported, speaking, enabled, setEnabled, speak, stop };
}
