// node --test scripts/   (npm test). Runs the script as Vercel does, with env vars, in a temp dir.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const script = resolve(dirname(fileURLToPath(import.meta.url)), "write-static-config.mjs");
const webRoot = resolve(dirname(script), "..");

function run(env) {
  const out = mkdtempSync(join(tmpdir(), "tg-cfg-"));
  // the script takes its output dir relative to web/, so pass a relative path to the temp dir
  const rel = relative(webRoot, out);
  const r = spawnSync(process.execPath, [script, rel], {
    env: { PATH: process.env.PATH, ...env }, encoding: "utf8",
  });
  let config = null;
  if (r.status === 0) config = JSON.parse(readFileSync(join(out, "config.json"), "utf8"));
  return { status: r.status, stderr: r.stderr, config };
}

test("no variables: recorded demo mode, no endpoints", () => {
  const { status, config } = run({});
  assert.equal(status, 0);
  assert.deepEqual(config, {
    environment: "demo", apiBaseUrl: "", agentBaseUrl: "", auth: { mode: "none" },
    credentials: "same-origin", allowEndpointOverride: true,
  });
});

test("https endpoints are kept, trailing slashes dropped", () => {
  const { status, config } = run({ VITE_API_URL: "https://api.example.com/api///", VITE_AGENT_URL: "https://agent.example.com" });
  assert.equal(status, 0);
  assert.equal(config.apiBaseUrl, "https://api.example.com/api");
  assert.equal(config.agentBaseUrl, "https://agent.example.com");
});

test("plain http to a public host fails the build (mixed content)", () => {
  const { status, stderr } = run({ VITE_API_URL: "http://api.example.com" });
  assert.equal(status, 1);
  assert.match(stderr, /VITE_API_URL must be an https URL/);
});

test("http to localhost is allowed (local preview)", () => {
  assert.equal(run({ VITE_API_URL: "http://localhost:8000" }).status, 0);
});

test("garbage and embedded credentials are rejected", () => {
  assert.equal(run({ VITE_API_URL: "not a url" }).status, 1);
  const r = run({ VITE_AGENT_URL: "https://user:secret@agent.example.com" });
  assert.equal(r.status, 1);
  assert.doesNotMatch(r.stderr, /secret/, "the error must not echo the credential");
});
