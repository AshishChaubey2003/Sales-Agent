import type { RecognitionLike } from "../voice/speechInput";

export class FakeRecognition implements RecognitionLike {
  static instances: FakeRecognition[] = [];
  lang = "";
  continuous = true;
  interimResults = false;
  maxAlternatives = 0;
  onstart: (() => void) | null = null;
  onaudiostart: (() => void) | null = null;
  onresult: RecognitionLike["onresult"] = null;
  onerror: RecognitionLike["onerror"] = null;
  onend: (() => void) | null = null;
  started = 0;
  aborted = false;
  constructor() {
    FakeRecognition.instances.push(this);
  }
  start() {
    this.started += 1;
    this.onstart?.();
  }
  stop() {
    this.onend?.();
  }
  abort() {
    this.aborted = true;
  }
  // test controls
  audio() {
    this.onaudiostart?.();
  }
  say(text: string, isFinal: boolean) {
    this.onresult?.({ resultIndex: 0, results: [Object.assign([{ transcript: text }], { isFinal, 0: { transcript: text } })] as never });
  }
  fail(code: string) {
    this.onerror?.({ error: code });
    this.onend?.();
  }
}

export function installRecognition() {
  FakeRecognition.instances = [];
  (window as unknown as Record<string, unknown>).SpeechRecognition = FakeRecognition;
}
export function removeRecognition() {
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;
}

export function installSynthesis() {
  const spoken: string[] = [];
  const synth = {
    speak: vi.fn((u: { text: string; onstart?: () => void }) => {
      spoken.push(u.text);
      u.onstart?.();
    }),
    cancel: vi.fn(),
  };
  Object.defineProperty(window, "speechSynthesis", { value: synth, configurable: true });
  (globalThis as unknown as Record<string, unknown>).SpeechSynthesisUtterance = class {
    text: string;
    lang = "";
    onstart: (() => void) | null = null;
    onend: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor(text: string) {
      this.text = text;
    }
  };
  return { synth, spoken };
}
export function removeSynthesis() {
  delete (window as unknown as Record<string, unknown>).speechSynthesis;
}
