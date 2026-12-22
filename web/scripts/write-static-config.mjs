// Writes dist/config.json for static hosting (Vercel), where the build is the deployment step.
//
// Without this file every page load asks for /config.json, gets a 404 and the browser logs an
// error, although the app handles it fine. The values are the same ones the app would fall back
// to (src/config.ts fallbackConfig): environment "demo", the optional build-time endpoints, and
// endpoint overrides typed in the UI allowed. The Docker image never runs this script and still
// deletes dist/config.json: there the deployment mounts its own file.
//
// Env (all optional): VITE_API_URL, VITE_AGENT_URL = public https URLs of the API and agent.
// An invalid URL fails the build, so a typo never ships silently.
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const out = resolve(root, process.argv[2] ?? "dist", "config.json");

function endpoint(name) {
  const v = (process.env[name] ?? "").trim().replace(/\/+$/, "");
  if (v === "") return "";
  let u;
  try {
    u = new URL(v);
  } catch {
    throw new Error(`${name} is not a valid URL: ${JSON.stringify(v)}`);
  }
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(u.hostname);
  if (u.protocol !== "https:" && !(u.protocol === "http:" && local)) {
    throw new Error(`${name} must be an https URL (an http URL is blocked as mixed content on an https site): ${v}`);
  }
  if (u.username || u.password) throw new Error(`${name} must not contain credentials`);
  return v;
}

try {
  const config = {
    environment: "demo",
    apiBaseUrl: endpoint("VITE_API_URL"),
    agentBaseUrl: endpoint("VITE_AGENT_URL"),
    auth: { mode: "none" },
    credentials: "same-origin",
    allowEndpointOverride: true,
  };
  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, JSON.stringify(config, null, 2) + "\n");
  console.log(`wrote ${out}: api=${config.apiBaseUrl || "(none, recorded mode)"} agent=${config.agentBaseUrl || "(none)"}`);
} catch (e) {
  console.error(`write-static-config: ${e.message}`);
  process.exit(1);
}
