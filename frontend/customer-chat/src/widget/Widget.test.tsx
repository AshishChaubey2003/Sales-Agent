import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CONFIG, baseRoutes, conversation, json, makeApi, sent } from "../test/helpers";
import { FakeRecognition, installRecognition, installSynthesis, removeRecognition, removeSynthesis } from "../test/fakeSpeech";
import { Widget } from "./Widget";
import type { WidgetOptions } from "./options";

const MSG = "POST /conversations/:id/messages";
const opts = (over: Partial<WidgetOptions> = {}): WidgetOptions => ({
  config: CONFIG,
  title: "Acme Sales",
  welcome: undefined,
  accent: undefined,
  accentInk: "#ffffff",
  position: "bottom-right",
  voiceEnabled: true,
  ...over,
});
const launcher = () => screen.getByRole("button", { name: /open chat|close chat/i });
const box = () => screen.getByLabelText("Your message");

beforeEach(() => {
  removeRecognition();
  removeSynthesis();
});
afterEach(() => {
  removeRecognition();
  removeSynthesis();
});

describe("widget lifecycle", () => {
  it("renders only the launcher at first and makes no network call until opened", () => {
    const { api, calls } = makeApi(baseRoutes());
    render(<Widget options={opts()} api={api} />);
    expect(launcher()).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(calls).toHaveLength(0);
  });

  it("opens, closes and reopens while keeping the same conversation (one session, one conversation)", async () => {
    const { api, calls } = makeApi({ ...baseRoutes(), [MSG]: () => json(200, sent("Welcome back")) });
    render(<Widget options={opts()} api={api} />);
    await userEvent.click(launcher());
    expect(await screen.findByRole("dialog", { name: "Acme Sales" })).toBeVisible();
    await screen.findByText("Online");
    await userEvent.type(box(), "hello{Enter}");
    await screen.findByText("Welcome back");
    await userEvent.click(screen.getByRole("button", { name: "Close chat window" }));
    expect(screen.getByRole("dialog", { hidden: true })).not.toBeVisible();
    expect(launcher()).toHaveFocus();
    await userEvent.click(launcher());
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(screen.getByText("Welcome back")).toBeVisible();
    expect(calls.filter((c) => c.path === "/sessions")).toHaveLength(1);
    expect(calls.filter((c) => c.path === "/conversations")).toHaveLength(1);
  });

  it("closes with Escape and returns focus to the launcher", async () => {
    const { api } = makeApi(baseRoutes());
    render(<Widget options={opts()} api={api} />);
    await userEvent.click(launcher());
    await screen.findByText("Online");
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { hidden: true })).not.toBeVisible();
    expect(launcher()).toHaveFocus();
  });

  it("shows the configured welcome text as plain text, never as HTML", async () => {
    const { api } = makeApi(baseRoutes());
    const welcome = "Hello <img src=x onerror=alert(1)> there";
    const { container } = render(<Widget options={opts({ welcome })} api={api} />);
    await userEvent.click(launcher());
    expect(await screen.findByText(welcome)).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });

  it("applies the accent through a CSS variable and the position class", () => {
    const { api } = makeApi(baseRoutes());
    const { container } = render(<Widget options={opts({ accent: "#ffee00", accentInk: "#000000", position: "bottom-left" })} api={api} />);
    const root = container.querySelector<HTMLElement>(".widget-root")!;
    expect(root.style.getPropertyValue("--brand")).toBe("#ffee00");
    expect(root.className).toContain("pos-bottom-left");
  });

  it("exposes open/close to the loader", async () => {
    const { api } = makeApi(baseRoutes());
    let control: { open(): void; close(): void } | null = null;
    render(<Widget options={opts()} api={api} onReady={(c) => (control = c)} />);
    act(() => control!.open());
    expect(await screen.findByRole("dialog")).toBeVisible();
    act(() => control!.close());
    expect(screen.getByRole("dialog", { hidden: true })).not.toBeVisible();
  });
});

describe("widget chat", () => {
  it("reuses the same client_message_id on retry and shows backend failures honestly", async () => {
    const { api, calls } = makeApi({
      ...baseRoutes(),
      [MSG]: [() => json(503, { detail: "brain_not_configured" }), () => json(200, sent("Here you go"))],
    });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.type(box(), "price?{Enter}");
    expect(await screen.findByText(/not available|unavailable|isn.t set up/i)).toBeInTheDocument();
    expect(screen.queryByText("Here you go")).not.toBeInTheDocument(); // no invented reply
    await userEvent.click(screen.getByRole("button", { name: /retry/i }));
    await screen.findByText("Here you go");
    const posts = calls.filter((c) => c.path.endsWith("/messages")).map((c) => (c.body as { client_message_id: string }).client_message_id);
    expect(posts).toHaveLength(2);
    expect(posts[0]).toBe(posts[1]);
  });

  it("ignores a second Send while a request is pending", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const { api, calls } = makeApi({ ...baseRoutes(), [MSG]: async () => (await gate, json(200, sent("done"))) });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.type(box(), "a");
    const send = screen.getByRole("button", { name: "Send" });
    await userEvent.click(send);
    await userEvent.click(send);
    release();
    await screen.findByText("done");
    expect(calls.filter((c) => c.path.endsWith("/messages"))).toHaveLength(1);
  });

  it("requests a human handoff", async () => {
    const { api, calls } = makeApi({ ...baseRoutes(), "POST /conversations/:id/handoff": () => json(200, conversation({ status: "handed_off" })) });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.click(screen.getByRole("button", { name: "Talk to a person" }));
    expect((await screen.findAllByText(/passed to our team/i)).length).toBeGreaterThan(0);
    expect(calls.some((c) => c.path.endsWith("/handoff"))).toBe(true);
  });

  it("ends the chat and offers a new one", async () => {
    const { api } = makeApi({ ...baseRoutes(), "POST /conversations/:id/close": () => json(200, conversation({ status: "closed" })) });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.click(screen.getByRole("button", { name: "End chat" }));
    expect(await screen.findByRole("button", { name: "Start new chat" })).toBeInTheDocument();
  });
});

describe("widget security", () => {
  const GENERIC = { detail: "Access denied" };

  it("shows one generic message for an invalid tenant key, wrong origin or disabled widget (backend 403)", async () => {
    const { api } = makeApi({ "POST /sessions": () => json(403, GENERIC) });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByRole("button", { name: "Try again" });
    expect(screen.getByRole("alert").textContent).not.toMatch(/origin|key|tenant|token/i);
    expect(screen.getByText("Unavailable")).toBeInTheDocument();
  });

  it("handles an expired visitor token (401) by stopping and offering a fresh session", async () => {
    const { api } = makeApi({ ...baseRoutes(), [MSG]: () => json(401, { detail: "expired" }) });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.type(box(), "hi{Enter}");
    expect(await screen.findByRole("button", { name: "Start new chat" })).toBeInTheDocument();
    expect(screen.getByText("Session expired")).toBeInTheDocument();
  });

  it("treats another tenant's or visitor's conversation as not found (404) without leaking details", async () => {
    const { api } = makeApi({ ...baseRoutes(), [MSG]: () => json(404, { detail: "Not found" }) });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.type(box(), "hi{Enter}");
    expect(await screen.findByText(/could not find this conversation/i)).toBeInTheDocument();
    expect(screen.getByRole("alert").textContent).not.toMatch(/tenant|visitor|token|forbidden/i);
  });

  it("never prints the token or key to the console or the page", async () => {
    const spies = (["log", "warn", "error", "info", "debug"] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}));
    const { api } = makeApi({ ...baseRoutes(), [MSG]: () => json(500, { detail: "boom" }) });
    const { container } = render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.type(box(), "hi{Enter}");
    await screen.findAllByRole("alert");
    const logged = spies.flatMap((s) => s.mock.calls.flat()).map(String).join(" ");
    for (const secret of ["visitor-token-abc", CONFIG.publicKey]) {
      expect(logged).not.toContain(secret);
      expect(container.innerHTML).not.toContain(secret);
    }
    spies.forEach((s) => s.mockRestore());
  });
});

describe("widget voice", () => {
  const rec = () => FakeRecognition.instances[FakeRecognition.instances.length - 1]!;

  it("falls back to text only when the browser has no speech support", async () => {
    const { api } = makeApi({ ...baseRoutes(), [MSG]: () => json(200, sent("text ok")) });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    expect(screen.getByRole("button", { name: "Start voice input" })).toBeDisabled();
    await userEvent.type(box(), "hi{Enter}");
    await screen.findByText("text ok");
  });

  it("hides every voice control when the site owner disables voice", async () => {
    installRecognition();
    installSynthesis();
    const { api } = makeApi(baseRoutes());
    render(<Widget options={opts({ voiceEnabled: false })} api={api} defaultOpen />);
    await screen.findByText("Online");
    expect(screen.queryByRole("button", { name: /voice input/i })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Read replies aloud")).not.toBeInTheDocument();
  });

  it("does not open the microphone on load or on opening the panel, only on an explicit click", async () => {
    installRecognition();
    const { api } = makeApi(baseRoutes());
    render(<Widget options={opts()} api={api} />);
    await userEvent.click(launcher());
    await screen.findByText("Online");
    expect(FakeRecognition.instances).toHaveLength(0);
  });

  it("puts the transcript in an editable box and sends it only when the visitor does", async () => {
    installRecognition();
    const { api, calls } = makeApi({ ...baseRoutes(), [MSG]: () => json(200, sent("Sure")) });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    act(() => rec().audio());
    act(() => rec().say("oak chairs", true));
    act(() => rec().onend?.());
    expect(box()).toHaveValue("oak chairs");
    expect(calls.some((c) => c.path.endsWith("/messages"))).toBe(false);
    await userEvent.type(box(), " please");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByText("Sure");
    expect(calls.find((c) => c.path.endsWith("/messages"))?.body).toMatchObject({ content: "oak chairs please" });
  });

  it("explains a denied microphone and keeps typing available", async () => {
    installRecognition();
    const { api } = makeApi(baseRoutes());
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    act(() => rec().fail("not-allowed"));
    expect(await screen.findByText(/microphone.*(blocked|denied|allow)/i)).toBeInTheDocument();
    expect(box()).toBeEnabled();
  });

  it("reads replies aloud only when switched on, can stop, and stops when the panel is closed", async () => {
    const { synth, spoken } = installSynthesis();
    installRecognition();
    const { api } = makeApi({ ...baseRoutes(), [MSG]: [() => json(200, sent("one")), () => json(200, sent("two", { customer_seq: 3, assistant_seq: 4 }))] });
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.type(box(), "a{Enter}");
    await screen.findByText("one");
    expect(spoken).toEqual([]); // off by default
    await userEvent.click(screen.getByLabelText("Read replies aloud"));
    await userEvent.type(box(), "b{Enter}");
    await waitFor(() => expect(spoken).toEqual(["two"]));
    synth.cancel.mockClear();
    await userEvent.click(screen.getByRole("button", { name: "Close chat window" }));
    expect(synth.cancel).toHaveBeenCalled();
  });

  it("releases the microphone when the panel is closed mid-dictation", async () => {
    installRecognition();
    const { api } = makeApi(baseRoutes());
    render(<Widget options={opts()} api={api} defaultOpen />);
    await screen.findByText("Online");
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    act(() => rec().audio());
    await userEvent.click(screen.getByRole("button", { name: "Close chat window" }));
    expect(screen.queryByText(/Listening/)).toBeNull(); // dictation was stopped, not left running
  });
});
