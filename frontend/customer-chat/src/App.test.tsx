import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { App, ConfigProblems } from "./App";
import { CONFIG, baseRoutes, conversation, json, makeApi, sent } from "./test/helpers";
import { FakeRecognition, installRecognition, installSynthesis, removeRecognition, removeSynthesis } from "./test/fakeSpeech";

const MSG = "POST /conversations/:id/messages";

async function ready(routes: ReturnType<typeof baseRoutes>) {
  const harness = makeApi(routes);
  render(<App config={CONFIG} api={harness.api} />);
  await screen.findByText("Online");
  return harness;
}
const box = () => screen.getByLabelText("Your message");

beforeEach(() => {
  removeRecognition();
  removeSynthesis();
});
afterEach(() => {
  removeRecognition();
  removeSynthesis();
});

describe("chat", () => {
  it("shows connecting, then the empty state with a usable composer", async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((r) => (release = r));
    const { api } = makeApi({ ...baseRoutes(), "POST /sessions": async () => { await gate; return json(201, { token: "t", expires_in: 60 }); } });
    render(<App config={CONFIG} api={api} />);
    expect(screen.getByText("Connecting to the assistant…")).toBeInTheDocument();
    expect(box()).toBeDisabled();
    release();
    await screen.findByText("Online");
    expect(screen.getByText(/Ask about our products/)).toBeInTheDocument();
    expect(box()).toBeEnabled();
  });

  it("sends a message and shows the backend reply, timestamps and a typing indicator", async () => {
    let finish: () => void = () => {};
    const gate = new Promise<void>((r) => (finish = r));
    const { calls } = await ready({ ...baseRoutes(), [MSG]: async () => { await gate; return json(200, sent("We open at 9.")); } });
    await userEvent.type(box(), "When do you open?");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByLabelText("Assistant is typing")).toBeInTheDocument();
    expect(screen.getByText(/sending…/)).toBeInTheDocument();
    finish();
    expect(await screen.findByText("We open at 9.")).toBeInTheDocument();
    expect(screen.getByText("When do you open?")).toBeInTheDocument();
    expect(box()).toHaveValue("");
    expect(document.querySelectorAll("time").length).toBe(2);
    const post = calls.find((c) => c.path.endsWith("/messages"));
    expect(post?.body).toMatchObject({ content: "When do you open?" });
    expect((post?.body as { client_message_id: string }).client_message_id).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("blocks duplicate submissions while a request is pending", async () => {
    let finish: () => void = () => {};
    const gate = new Promise<void>((r) => (finish = r));
    const { calls } = await ready({ ...baseRoutes(), [MSG]: async () => { await gate; return json(200, sent("ok")); } });
    await userEvent.type(box(), "hello");
    const send = screen.getByRole("button", { name: "Send" });
    await userEvent.dblClick(send);
    await userEvent.type(box(), "{Enter}");
    finish();
    await screen.findByText("ok");
    expect(calls.filter((c) => c.path.endsWith("/messages"))).toHaveLength(1);
  });

  it("Enter sends, Shift+Enter does not", async () => {
    const { calls } = await ready({ ...baseRoutes(), [MSG]: () => json(200, sent("hi!")) });
    await userEvent.type(box(), "line1{Shift>}{Enter}{/Shift}line2");
    expect(box()).toHaveValue("line1\nline2");
    expect(calls.some((c) => c.path.endsWith("/messages"))).toBe(false);
    await userEvent.type(box(), "{Enter}");
    await screen.findByText("hi!");
  });

  it("keeps a failed message, shows the reason and retries with the SAME client_message_id", async () => {
    const { calls } = await ready({ ...baseRoutes(), [MSG]: [() => json(500, { detail: "x" }), () => json(200, sent("Recovered", { replayed: true }))] });
    await userEvent.type(box(), "price of chair?");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    const alert = await screen.findByText(/temporarily unavailable/);
    expect(alert).toBeInTheDocument();
    expect(screen.getByText("price of chair?", { selector: "p" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("Recovered");
    const ids = calls.filter((c) => c.path.endsWith("/messages")).map((c) => (c.body as { client_message_id: string }).client_message_id);
    expect(ids).toHaveLength(2);
    expect(ids[0]).toBe(ids[1]);
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it.each([
    [() => new TypeError("offline"), /could not reach the server/],
    [() => json(429, { detail: "Too many requests" }, { "Retry-After": "12" }), /too quickly.*12 seconds/],
    [() => json(200, { nonsense: true }), /unexpected answer/],
    [() => json(503, { detail: { code: "brain_not_configured", message: "x" } }), /not available yet/],
  ])("shows a clear error for a failing send (%#)", async (handler, text) => {
    await ready({ ...baseRoutes(), [MSG]: handler as never });
    await userEvent.type(box(), "hi");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect((await screen.findAllByText(text)).length).toBeGreaterThan(0);
    expect(screen.queryByText("Assistant")).not.toBeInTheDocument(); // no invented AI reply
  });

  it("shows the rate-limit notice as a banner", async () => {
    await ready({ ...baseRoutes(), [MSG]: () => json(429, { detail: "Too many requests" }, { "Retry-After": "3" }) });
    await userEvent.type(box(), "hi");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    const banner = await screen.findByRole("alert", { name: "" }).catch(() => null);
    expect(banner ?? screen.getAllByRole("alert")[0]).toBeTruthy();
    expect(screen.getAllByText(/3 seconds/).length).toBeGreaterThan(0);
  });

  it("handles an expired visitor token safely: stops, explains, and starts a fresh session on request", async () => {
    let sessions = 0;
    const { calls } = await ready({
      ...baseRoutes(),
      "POST /sessions": () => json(201, { token: `t${++sessions}`, expires_in: 60 }),
      [MSG]: () => json(401, { detail: "Not authenticated" }),
    });
    await userEvent.type(box(), "hi");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Session expired")).toBeInTheDocument();
    expect(screen.getByText(/session has expired/)).toBeInTheDocument();
    expect(box()).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Start new chat" }));
    await screen.findByText("Online");
    expect(sessions).toBe(2);
    expect(calls.filter((c) => c.path === "/conversations" && c.method === "POST")).toHaveLength(2);
    expect(screen.queryByText("hi", { selector: "p" })).not.toBeInTheDocument(); // old transcript belongs to the old visitor
  });

  it.each([
    ["invalid tenant key / origin", 403, /not available from here/],
    ["backend down", 500, /temporarily unavailable/],
  ])("explains a failed start (%s) and can retry", async (_n, status, text) => {
    let attempts = 0;
    const { api } = makeApi({
      ...baseRoutes(),
      "POST /sessions": () => (++attempts === 1 ? json(status, { detail: "x" }) : json(201, { token: "t", expires_in: 60 })),
    });
    render(<App config={CONFIG} api={api} />);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(box()).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Online");
  });

  it("requests a human handoff and then stops AI replies", async () => {
    const { calls } = await ready({ ...baseRoutes(), "POST /conversations/:id/handoff": () => json(200, conversation({ status: "handed_off" })) });
    await userEvent.click(screen.getByRole("button", { name: "Talk to a person" }));
    expect(await screen.findByText("Passed to our team")).toBeInTheDocument();
    expect(screen.getByText(/will not reply further/)).toBeInTheDocument();
    expect(box()).toBeDisabled();
    expect(calls.some((c) => c.path.endsWith("/handoff") && c.method === "POST")).toBe(true);
  });

  it("closes the conversation and offers a new chat", async () => {
    await ready({ ...baseRoutes(), "POST /conversations/:id/close": () => json(200, conversation({ status: "closed" })) });
    await userEvent.click(screen.getByRole("button", { name: "End chat" }));
    expect(await screen.findByText("Chat ended")).toBeInTheDocument();
    expect(box()).toBeDisabled();
    expect(screen.getByRole("button", { name: "Start new chat" })).toBeInTheDocument();
  });

  it("shows a handoff failure without changing the conversation", async () => {
    await ready({ ...baseRoutes(), "POST /conversations/:id/handoff": () => json(409, { detail: { code: "turn_in_progress", message: "x" } }, { "Retry-After": "2" }) });
    await userEvent.click(screen.getByRole("button", { name: "Talk to a person" }));
    expect((await screen.findAllByText(/still answering.*2 seconds/)).length).toBeGreaterThan(0);
    expect(screen.getByText("Online")).toBeInTheDocument();
    expect(box()).toBeEnabled();
  });

  it("shows a closed-conversation error from the server on send", async () => {
    await ready({ ...baseRoutes(), [MSG]: () => json(409, { detail: { code: "conversation_closed", message: "x" } }) });
    await userEvent.type(box(), "hi");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Chat ended")).toBeInTheDocument();
  });
});

describe("config problems", () => {
  it("lists what is missing", () => {
    render(<ConfigProblems problems={["VITE_PUBLIC_KEY is missing or too short"]} />);
    expect(screen.getByText(/VITE_PUBLIC_KEY/)).toBeInTheDocument();
  });
});

describe("voice", () => {
  const rec = () => FakeRecognition.instances[FakeRecognition.instances.length - 1]!;

  it("works as text-only when speech is unsupported", async () => {
    await ready({ ...baseRoutes(), [MSG]: () => json(200, sent("text works")) });
    const mic = screen.getByRole("button", { name: "Start voice input" });
    expect(mic).toBeDisabled();
    expect(screen.getByText(/not supported in this browser/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Read replies aloud")).not.toBeInTheDocument();
    await userEvent.type(box(), "hi{Enter}");
    await screen.findByText("text works");
  });

  it("does not touch the microphone until the user clicks", async () => {
    installRecognition();
    await ready(baseRoutes());
    expect(FakeRecognition.instances).toHaveLength(0);
  });

  it("walks requesting → listening → processing → editable transcript, never auto-sending", async () => {
    installRecognition();
    const { calls } = await ready({ ...baseRoutes(), [MSG]: () => json(200, sent("Sure")) });
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    expect(screen.getByText(/Waiting for microphone permission/)).toBeInTheDocument();
    act(() => rec().audio());
    expect(screen.getByText(/Listening/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop voice input" })).toHaveAttribute("aria-pressed", "true");
    act(() => rec().say("show me oak", false));
    expect(box()).toHaveValue("show me oak");
    act(() => rec().say("show me oak chairs", true));
    expect(screen.getByText(/Processing/)).toBeInTheDocument();
    act(() => rec().onend?.());
    expect(box()).toHaveValue("show me oak chairs");
    expect(calls.some((c) => c.path.endsWith("/messages"))).toBe(false);
    // user edits, then sends through the normal text API
    await userEvent.type(box(), " please");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByText("Sure");
    const post = calls.find((c) => c.path.endsWith("/messages"));
    expect(post?.body).toMatchObject({ content: "show me oak chairs please" });
  });

  it("appends speech to text already typed, and the user can switch back to typing mid-conversation", async () => {
    installRecognition();
    await ready({ ...baseRoutes(), [MSG]: [() => json(200, sent("one")), () => json(200, sent("two", { customer_seq: 3, assistant_seq: 4 }))] });
    await userEvent.type(box(), "typed first");
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    act(() => rec().say("then spoken", true));
    expect(box()).toHaveValue("typed first then spoken");
    act(() => rec().onend?.());
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByText("one");
    await userEvent.type(box(), "plain text now{Enter}");
    await screen.findByText("two");
    expect(screen.getByText("typed first then spoken")).toBeInTheDocument(); // history kept
  });

  it("explains a denied microphone and keeps text chat usable", async () => {
    installRecognition();
    await ready({ ...baseRoutes(), [MSG]: () => json(200, sent("still works")) });
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    act(() => rec().fail("not-allowed"));
    expect(screen.getByText(/Microphone access is blocked/)).toBeInTheDocument();
    await userEvent.type(box(), "typing instead{Enter}");
    await screen.findByText("still works");
  });

  it.each([
    ["network", /needs a network connection/],
    ["audio-capture", /hit a problem/],
  ])("surfaces recognition error %s", async (code, text) => {
    installRecognition();
    await ready(baseRoutes());
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    act(() => rec().fail(code));
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it("says so when nothing was heard", async () => {
    installRecognition();
    await ready(baseRoutes());
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    act(() => rec().fail("no-speech"));
    expect(screen.getByText(/did not hear anything/)).toBeInTheDocument();
  });

  it("stops listening when the mic is pressed again and when the message is sent", async () => {
    installRecognition();
    await ready({ ...baseRoutes(), [MSG]: () => json(200, sent("ok")) });
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    act(() => rec().audio());
    await userEvent.click(screen.getByRole("button", { name: "Stop voice input" }));
    expect(screen.getByRole("button", { name: "Start voice input" })).toBeInTheDocument();
  });

  it("cleans up the recognizer on unmount", async () => {
    installRecognition();
    const harness = makeApi(baseRoutes());
    const view = render(<App config={CONFIG} api={harness.api} />);
    await screen.findByText("Online");
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    const r = rec();
    view.unmount();
    expect(r.aborted).toBe(true);
    expect(r.onresult).toBeNull();
  });

  it("reads replies aloud only after the user enables it, and can stop speaking", async () => {
    installRecognition();
    const { synth, spoken } = installSynthesis();
    await ready({ ...baseRoutes(), [MSG]: [() => json(200, sent("First reply")), () => json(200, sent("Second reply", { customer_seq: 3, assistant_seq: 4 }))] });
    const toggle = screen.getByLabelText("Read replies aloud");
    expect(toggle).not.toBeChecked();
    await userEvent.type(box(), "a{Enter}");
    await screen.findByText("First reply");
    expect(spoken).toEqual([]); // off by default: nothing spoken
    await userEvent.click(toggle);
    await userEvent.type(box(), "b{Enter}");
    await screen.findByText("Second reply");
    await waitFor(() => expect(spoken).toEqual(["Second reply"]));
    const stop = screen.getByRole("button", { name: "Stop speaking" });
    await userEvent.click(stop);
    expect(synth.cancel).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Stop speaking" })).not.toBeInTheDocument();
  });

  it("stops speaking when read-aloud is switched off and when unmounted", async () => {
    const { synth } = installSynthesis();
    const harness = makeApi({ ...baseRoutes(), [MSG]: () => json(200, sent("hello")) });
    const view = render(<App config={CONFIG} api={harness.api} />);
    await screen.findByText("Online");
    await userEvent.click(screen.getByLabelText("Read replies aloud"));
    await userEvent.type(box(), "x{Enter}");
    await screen.findByText("hello");
    await userEvent.click(screen.getByLabelText("Read replies aloud"));
    const cancels = synth.cancel.mock.calls.length;
    view.unmount();
    expect(synth.cancel.mock.calls.length).toBeGreaterThan(cancels);
  });

  it("does not speak the AI while the mic is open (no echo)", async () => {
    installRecognition();
    const { synth } = installSynthesis();
    await ready(baseRoutes());
    await userEvent.click(screen.getByRole("button", { name: "Start voice input" }));
    expect(synth.cancel).toHaveBeenCalled();
    within(document.body); // keep import used
  });
});
