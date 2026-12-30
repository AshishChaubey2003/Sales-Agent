// Tiny static server for the example host page (no dependencies).
//   npm run build:widget
//   DEMO_TENANT_ID=... DEMO_TENANT_KEY=... DEMO_API_BASE_URL=http://127.0.0.1:8000 npm run demo
// The page and widget.js are served from this origin; the tenant's allowed origins on the
// backend must include it (default http://127.0.0.1:5180). Values are read from the
// environment at start-up and are never written to disk.
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const port = Number(process.env.DEMO_PORT ?? "5180");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const label = process.env.DEMO_BACKEND_LABEL ?? "";

const page = () =>
  readFileSync(join(root, "demo", "index.html"), "utf8")
    .replaceAll("{{TENANT_ID}}", esc(process.env.DEMO_TENANT_ID))
    .replaceAll("{{TENANT_KEY}}", esc(process.env.DEMO_TENANT_KEY))
    .replaceAll("{{API_BASE_URL}}", esc(process.env.DEMO_API_BASE_URL))
    .replaceAll("{{BACKEND_LABEL}}", esc(label || "Real backend (whatever model the server is configured with)"));

createServer((req, res) => {
  const url = new URL(req.url ?? "/", "http://x");
  if (url.pathname === "/" || url.pathname === "/index.html") {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" });
    res.end(page());
  } else if (url.pathname === "/widget.js") {
    res.writeHead(200, { "Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-store" });
    res.end(readFileSync(join(root, "dist-widget", "widget.js")));
  } else if (url.pathname === "/favicon.ico") {
    res.writeHead(204);
    res.end();
  } else {
    res.writeHead(404, { "Content-Type": "text/plain" });
    res.end("Not found");
  }
}).listen(port, "127.0.0.1", () => console.log(`demo host page on http://127.0.0.1:${port}/`));
