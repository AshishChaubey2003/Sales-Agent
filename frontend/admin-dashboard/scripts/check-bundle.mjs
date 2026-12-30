// Fails the build if a browser bundle contains a server secret name or a hard-coded
// development URL. Usage: node scripts/check-bundle.mjs dist dist-widget
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const FORBIDDEN = [
  /VISITOR_TOKEN_SECRET/i,
  /GROQ_API_KEY/i,
  /PLATFORM_ADMIN_TOKEN/i,
  /APP_RUNTIME_PASSWORD/i,
  /gsk_[A-Za-z0-9]{20,}/, // shape of a Groq key
  /https?:\/\/(localhost|127\.0\.0\.1|\[::1\])/i, // no development URLs in production output
];

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) yield* files(p);
    else if (/\.(js|css|html|map)$/.test(name)) yield p;
  }
}

let bad = 0;
let scanned = 0;
for (const dir of process.argv.slice(2)) {
  for (const file of files(dir)) {
    scanned += 1;
    const text = readFileSync(file, "utf8");
    for (const re of FORBIDDEN) {
      if (re.test(text)) {
        console.error(`FORBIDDEN pattern ${re} found in ${file}`);
        bad += 1;
      }
    }
  }
}
if (scanned === 0) {
  console.error("no files scanned: did the build run?");
  process.exit(2);
}
if (bad > 0) process.exit(1);
console.log(`bundle check passed (${scanned} files scanned)`);
