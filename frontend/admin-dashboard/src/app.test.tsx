import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CONV, CONV2, HO, LEAD, TENANT, conv, handoff, lead, mount, page, stats } from "./test/helpers";

const base = {
  "GET /stats": () => ({ body: stats }),
  "GET /conversations": () => ({ body: page([conv(CONV), conv(CONV2, { status: "handed_off" })]) }),
  "GET /leads": () => ({ body: page([lead]) }),
  "GET /handoffs": () => ({ body: page([handoff]) }),
};

describe("sign-in and workspace", () => {
  it("shows the sign-in screen when signed out", async () => {
    mount(base, "#/overview", { signedIn: false });
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("asks for a workspace id and validates it", async () => {
    mount(base, "#/overview", { tenant: null });
    const input = await screen.findByLabelText("Workspace id");
    await userEvent.type(input, "not-a-uuid");
    await userEvent.click(screen.getByRole("button", { name: "Open workspace" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("UUID");
    await userEvent.clear(input);
    await userEvent.type(input, TENANT);
    await userEvent.click(screen.getByRole("button", { name: "Open workspace" }));
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
  });
});

describe("returning to the page you were on", () => {
  it("restores the saved route after the login redirect and ignores unsafe values", async () => {
    sessionStorage.setItem("sa.admin.return", "#/leads");
    mount(base, "#/");
    expect(await screen.findByRole("heading", { name: "Leads", level: 1 })).toBeInTheDocument();
    expect(sessionStorage.getItem("sa.admin.return")).toBeNull();
    sessionStorage.setItem("sa.admin.return", "javascript:alert(1)");
    mount(base, "#/");
    expect(await screen.findByRole("heading", { name: "Overview", level: 1 })).toBeInTheDocument();
  });
});

describe("Overview", () => {
  it("shows the real numbers from the API and the open handoff", async () => {
    mount(base);
    expect(await screen.findByText("42")).toBeInTheDocument();
    expect(screen.getByText("Total conversations")).toBeInTheDocument();
    expect(screen.getByText("380")).toBeInTheDocument();
    expect(screen.getByText(/not reported by the API yet/)).toBeInTheDocument();
    expect(await screen.findByText("Visitor asked for a person")).toBeInTheDocument();
  });

  it("shows an error with retry when stats fail, and recovers", async () => {
    let fail = true;
    mount({ ...base, "GET /stats": () => (fail ? { status: 503, body: {} } : { body: stats }) });
    expect(await screen.findByText("Service unavailable")).toBeInTheDocument();
    fail = false;
    await userEvent.click(screen.getAllByRole("button", { name: "Try again" })[0] as HTMLElement);
    expect(await screen.findByText("42")).toBeInTheDocument();
  });

  it("explains a 403 as a missing permission instead of fake data", async () => {
    mount({ ...base, "GET /stats": () => ({ status: 403, body: { detail: "Forbidden" } }) });
    expect(await screen.findByText("No access")).toBeInTheDocument();
    expect(screen.queryByText("42")).not.toBeInTheDocument();
  });

  it("shows empty states", async () => {
    mount({ ...base, "GET /conversations": () => ({ body: page([]) }), "GET /handoffs": () => ({ body: page([]) }) });
    expect(await screen.findByText("No conversations yet")).toBeInTheDocument();
    expect(await screen.findByText("Nothing waiting")).toBeInTheDocument();
  });
});

describe("Conversations", () => {
  it("lists conversations with who is handling them and filters by status on the server", async () => {
    const { calls } = mount(base, "#/conversations");
    expect(await screen.findByText("AI assistant", { selector: "td" })).toBeInTheDocument();
    expect(screen.getByText("Human team")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Status"), "handed_off");
    await waitFor(() => expect(calls.some((c) => c.path === "/conversations" && c.search.includes("status=handed_off"))).toBe(true));
  });

  it("joins the customer name from the lead and searches the loaded rows", async () => {
    mount(base, "#/conversations");
    expect(await screen.findByText("A*** K***")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Search loaded conversations"), "zzzz");
    expect(await screen.findByText("No match")).toBeInTheDocument();
  });

  it("shows the transcript, handoff card and the no-reply notice", async () => {
    mount(
      {
        ...base,
        [`GET /conversations/${CONV}`]: () => ({
          body: { conversation: conv(CONV, { status: "handed_off" }), redacted: false, messages: [{ seq: 1, role: "customer", content: "Hello there", intent: null, stage: "discovery" }, { seq: 2, role: "assistant", content: "Hi! How can I help?", intent: null, stage: "discovery" }] },
        }),
      },
      `#/conversations/${CONV}`,
    );
    expect(await screen.findByText("Hello there")).toBeInTheDocument();
    expect(screen.getByText("Hi! How can I help?")).toBeInTheDocument();
    expect(await screen.findByText(/not supported by the API yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Acknowledge" })).toBeInTheDocument();
  });

  it("marks redacted transcripts instead of showing text", async () => {
    mount(
      { ...base, [`GET /conversations/${CONV}`]: () => ({ body: { conversation: conv(CONV), redacted: true, messages: [{ seq: 1, role: "customer", content: null, intent: null, stage: "x" }] } }) },
      `#/conversations/${CONV}`,
    );
    expect(await screen.findByText(/can see this conversation's details but not the message text/)).toBeInTheDocument();
  });

  it("renders message content as text, never HTML", async () => {
    mount(
      { ...base, [`GET /conversations/${CONV}`]: () => ({ body: { conversation: conv(CONV), redacted: false, messages: [{ seq: 1, role: "customer", content: "<img src=x onerror=alert(1)>", intent: null, stage: "x" }] } }) },
      `#/conversations/${CONV}`,
    );
    expect(await screen.findByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
  });
});

describe("Handoffs", () => {
  it("acknowledges a pending handoff and reloads", async () => {
    let status = "open";
    const { calls } = mount(
      {
        ...base,
        "GET /handoffs": () => ({ body: page([{ ...handoff, status }]) }),
        [`POST /handoffs/${HO}/acknowledge`]: () => {
          status = "acknowledged";
          return { body: { ...handoff, status } };
        },
      },
      "#/handoffs",
    );
    await userEvent.click(await screen.findByRole("button", { name: "Acknowledge" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path.endsWith("/acknowledge"))).toBe(true));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Acknowledge" })).not.toBeInTheDocument());
  });

  it("shows a conflict message when the server refuses the move", async () => {
    mount({ ...base, [`POST /handoffs/${HO}/resolve`]: () => ({ status: 409, body: { detail: "Handoff cannot be moved" } }) }, "#/handoffs");
    await userEvent.click(await screen.findByRole("button", { name: "Mark resolved" }));
    expect(await screen.findByText("Handoff cannot be moved")).toBeInTheDocument();
  });

  it("filters by tab using the server status parameter", async () => {
    const { calls } = mount(base, "#/handoffs");
    await screen.findByRole("tab", { name: "Pending" });
    await userEvent.click(screen.getByRole("tab", { name: "History" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/handoffs" && c.search.includes("status=resolved"))).toBe(true));
  });
});

describe("Leads", () => {
  it("lists masked leads and filters", async () => {
    mount(base, "#/leads");
    expect(await screen.findByText("a***@example.com")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Search loaded leads"), "nomatch");
    expect(await screen.findByText("No match")).toBeInTheDocument();
  });

  it("asks for confirmation before revealing, then shows full details", async () => {
    const { calls } = mount({ ...base, [`GET /leads/${LEAD}`]: () => ({ body: { ...lead, name: "Asha Kumar", email: "asha@example.com", phone: "+911234567890" } }) }, `#/leads/${LEAD}`);
    await userEvent.click(await screen.findByRole("button", { name: "Reveal contact details" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(calls.some((c) => c.path === `/leads/${LEAD}`)).toBe(false);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Reveal" }));
    expect(await screen.findByText("asha@example.com")).toBeInTheDocument();
  });

  it("cancelling the dialog with Escape reveals nothing", async () => {
    const { calls } = mount(base, `#/leads/${LEAD}`);
    await userEvent.click(await screen.findByRole("button", { name: "Reveal contact details" }));
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(calls.some((c) => c.path === `/leads/${LEAD}`)).toBe(false);
  });

  it("explains a missing manage-leads permission on reveal", async () => {
    mount({ ...base, [`GET /leads/${LEAD}`]: () => ({ status: 403, body: { detail: "Forbidden" } }) }, `#/leads/${LEAD}`);
    await userEvent.click(await screen.findByRole("button", { name: "Reveal contact details" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Reveal" }));
    expect(await screen.findByText(/manage leads/)).toBeInTheDocument();
  });
});

describe("Widget settings", () => {
  const key = { configured: true, public_key: "pk_live_abc", allowed_origins: ["https://shop.example.com"], enabled: true };

  it("saves allowed origins through the real endpoint and validates input first", async () => {
    const { calls } = mount({ ...base, "GET /widget": () => ({ body: key }), "PUT /widget": (_u, c) => ({ body: { ...key, allowed_origins: (c.body as { allowed_origins: string[] }).allowed_origins } }) }, "#/widget");
    const input = await screen.findByLabelText("Add an origin");
    await userEvent.type(input, "https://shop.example.com/path");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no path");
    await userEvent.clear(input);
    await userEvent.type(input, "https://blog.example.com");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    await userEvent.click(screen.getByRole("button", { name: "Save origins" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ allowed_origins: ["https://shop.example.com", "https://blog.example.com"] }));
    expect(await screen.findByText("Allowed origins saved.")).toBeInTheDocument();
  });

  it("requires confirmation to rotate the key and to disable the widget", async () => {
    const { calls } = mount({ ...base, "GET /widget": () => ({ body: key }), "PUT /widget": () => ({ body: key }) }, "#/widget");
    await userEvent.click(await screen.findByRole("button", { name: /Rotate key/ }));
    expect(screen.getByRole("dialog")).toHaveTextContent("old one stops working");
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: "Disable widget" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Disable" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ enabled: false }));
  });

  it("offers key creation when none exists", async () => {
    const { calls } = mount({ ...base, "GET /widget": () => ({ body: { configured: false, public_key: null, allowed_origins: [], enabled: false } }), "PUT /widget": () => ({ body: key }) }, "#/widget");
    await userEvent.click(await screen.findByRole("button", { name: "Create widget key" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ rotate: true }));
  });

  it("builds a snippet with the workspace, key and escaped options, and says appearance is not stored", async () => {
    mount({ ...base, "GET /widget": () => ({ body: key }) }, "#/widget");
    await userEvent.type(await screen.findByLabelText("Widget title"), 'Hi "there" <b>');
    const snippet = screen.getByLabelText("Embed snippet");
    expect(snippet).toHaveTextContent(`data-tenant-id="${TENANT}"`);
    expect(snippet).toHaveTextContent('data-tenant-key="pk_live_abc"');
    expect(snippet.textContent).toContain('data-title="Hi &quot;there&quot; &lt;b&gt;"');
    expect(screen.getByText(/not stored on the server/)).toBeInTheDocument();
    expect(screen.getByText(/placeholders/)).toBeInTheDocument();
  });

  it("rejects an invalid accent colour in the snippet", async () => {
    mount({ ...base, "GET /widget": () => ({ body: key }) }, "#/widget");
    const hex = await screen.findByLabelText("Accent colour hex");
    await userEvent.clear(hex);
    await userEvent.type(hex, "red");
    expect(await screen.findByText(/Accent colour must look like/)).toBeInTheDocument();
    expect(screen.getByLabelText("Embed snippet").textContent).not.toContain("data-accent");
  });
});

describe("AI settings, Knowledge base, Team & account", () => {
  const settings = { default_language: "en", voice_recording_enabled: false, retention_messages_days: 365, retention_widget_sessions_days: 30, retention_ai_traces_days: 30, retention_voice_events_days: 30, retention_audit_days: 730 };

  it("saves the default language", async () => {
    const { calls } = mount({ ...base, "GET /settings": () => ({ body: settings }), "PATCH /settings": (_u, c) => ({ body: { ...settings, ...(c.body as object) } }) }, "#/ai");
    await userEvent.selectOptions(await screen.findByLabelText("Default language"), "hi");
    await userEvent.click(screen.getByRole("button", { name: "Save language" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ default_language: "hi" }));
    expect(screen.getByText(/does not report which AI provider or model/)).toBeInTheDocument();
  });

  it("says plainly that the knowledge base has no backend", async () => {
    mount(base, "#/knowledge");
    expect(await screen.findByText(/no knowledge-base or document API/)).toBeInTheDocument();
  });

  it("validates retention before sending and sends only valid values", async () => {
    const { calls } = mount({ ...base, "GET /settings": () => ({ body: settings }), "PATCH /settings": () => ({ body: settings }) }, "#/account");
    const messages = await screen.findByLabelText("Chat messages (days)");
    await userEvent.clear(messages);
    await userEvent.type(messages, "10");
    expect(await screen.findByText(/Voice events cannot be kept longer/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save retention" })).toBeDisabled();
    await userEvent.clear(messages);
    await userEvent.type(messages, "99999");
    expect(await screen.findByText(/1 to 3650/)).toBeInTheDocument();
    await userEvent.clear(messages);
    await userEvent.type(messages, "400");
    await userEvent.click(screen.getByRole("button", { name: "Save retention" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PATCH")?.body).toMatchObject({ retention_messages_days: 400 }));
    expect(screen.getByText(/Team management is not available yet/)).toBeInTheDocument();
  });

  it("shows the signed-in identity from the token for display", async () => {
    mount({ ...base, "GET /settings": () => ({ body: settings }) }, "#/account");
    expect(await screen.findByText("asha@example.com")).toBeInTheDocument();
  });
});

describe("navigation and accessibility", () => {
  it("marks the current page, has a skip link, and a mobile menu button", async () => {
    mount(base, "#/leads");
    await screen.findByRole("heading", { name: "Leads", level: 1 });
    expect(screen.getByRole("link", { name: "Leads" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Skip to content" })).toHaveAttribute("href", "#main");
    const menu = screen.getByRole("button", { name: "Open menu" });
    expect(menu).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "true");
    await userEvent.keyboard("{Escape}");
    expect(menu).toHaveAttribute("aria-expanded", "false");
  });

  it("never shows a send-reply box or invented sections' data", async () => {
    mount(base, "#/knowledge");
    await screen.findByRole("heading", { name: "Knowledge base", level: 1 });
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });
});
