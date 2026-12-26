// Checks the two Vercel configs (repo-root vercel.json and web/vercel.json) before deploying.
// web/vercel.json is used when the project's Root Directory is web. The root one uses Vercel
// services (beta): one public service "web" rooted at web/, mounted at / by the catch-all
// rewrite. Both must send the same security headers and run the same build.
// Run: npm run check:vercel (also in CI). Exits 1 with the reasons on any problem.
import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";

const WEB = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const ROOT = resolve(WEB, "..");
const problems = [];
const check = (ok, message) => { if (!ok) problems.push(message); };

function load(path) {
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch (e) {
    problems.push(`${path}: ${e.message}`);
    return null;
  }
}

const web = load(join(WEB, "vercel.json"));
const root = load(join(ROOT, "vercel.json"));
const pkg = load(join(WEB, "package.json"));

// Keys Vercel rejects at the top level of a services config (they belong to a service).
const SERVICE_ONLY = ["functions", "installCommand", "buildCommand", "devCommand", "ignoreCommand", "outputDirectory", "framework"];
const NAME = /^[a-z]([a-z0-9_-]*[a-z0-9])?$/;

function checkServices(root) {
  const services = root.services && typeof root.services === "object" ? root.services : {};
  const names = Object.keys(services);
  check(names.length > 0, "vercel.json must define services");
  for (const key of SERVICE_ONLY) check(!(key in root), `vercel.json: "${key}" is not allowed at the top level with services`);
  for (const name of names) {
    const s = services[name];
    check(NAME.test(name), `service name "${name}" must be lowercase letters, digits, - or _`);
    check(typeof s.root === "string" && existsSync(join(ROOT, s.root)), `service "${name}": root must be an existing folder`);
    for (const b of s.bindings ?? []) {
      // A binding injects the target's internal URL into the calling service; Vercel sets env.
      check(b.type === "service" && b.format === "url", `service "${name}": a binding needs type "service" and format "url"`);
      check(b.service in services && b.service !== name, `service "${name}": binding target "${b.service}" must be another service`);
      check(/^[A-Z][A-Z0-9_]*$/.test(b.env ?? ""), `service "${name}": binding env must be an UPPER_CASE variable name`);
    }
  }
  const rewrites = root.rewrites ?? [];
  for (const r of rewrites) {
    if (typeof r.destination === "object") check(r.destination.service in services, `rewrite ${r.source} targets unknown service "${r.destination.service}"`);
  }
  const catchAll = rewrites.findIndex((r) => r.source === "/(.*)");
  check(catchAll === rewrites.length - 1, "the catch-all /(.*) rewrite must exist and come last");
  check(rewrites[catchAll]?.destination?.service === "web", "the catch-all /(.*) rewrite must go to the web service");
  return services.web ?? {};
}

if (web && root && pkg) {
  const svc = checkServices(root);
  check(svc.root === "web" && svc.framework === "vite", 'service "web" must have root "web" and framework "vite"');
  check(isDeepStrictEqual(web.headers, svc.headers), 'web/vercel.json and the "web" service must have identical headers');
  check(isDeepStrictEqual(web.rewrites, svc.rewrites), 'web/vercel.json and the "web" service must have identical rewrites');
  check(web.buildCommand === "npm run build:vercel" && svc.buildCommand === web.buildCommand, 'buildCommand must be "npm run build:vercel" in both');
  check(web.installCommand === "npm ci" && svc.installCommand === web.installCommand, "install must use npm ci (lockfile) in both");
  check(web.outputDirectory === "dist" && svc.outputDirectory === web.outputDirectory, "outputDirectory must be dist in both");
  check(/write-static-config\.mjs/.test(pkg.scripts?.["build:vercel"] ?? ""), "build:vercel must write dist/config.json");
  check(/build-opening\.mjs/.test(pkg.scripts?.build ?? ""), "build must build the opening page");

  const all = (web.headers ?? []).find((h) => h.source === "/(.*)");
  const value = (key) => all?.headers.find((h) => h.key.toLowerCase() === key.toLowerCase())?.value ?? "";
  const csp = value("Content-Security-Policy");
  const directive = (name) => (csp.split(";").map((d) => d.trim()).find((d) => d.startsWith(name + " ")) ?? "").split(/\s+/).slice(1);
  check(csp !== "", "the /(.*) rule must set a Content-Security-Policy");
  check(isDeepStrictEqual(directive("script-src"), ["'self'"]), "script-src must be exactly 'self' (no inline scripts, CDNs or eval)");
  check(!csp.includes("unsafe-eval"), "CSP must not allow unsafe-eval");
  check(directive("object-src").includes("'none'") && directive("frame-ancestors").includes("'none'"), "CSP must keep object-src and frame-ancestors 'none'");
  for (const h of ["X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options", "Permissions-Policy"]) check(value(h) !== "", `missing header ${h}`);
  for (const rule of web.headers ?? []) {
    check(typeof rule.source === "string" && rule.source.startsWith("/"), `header source must start with /: ${rule.source}`);
    const cc = rule.headers.find((h) => h.key === "Cache-Control")?.value ?? "";
    if (cc.includes("immutable")) check(/assets\/\(\.\*\)$/.test(rule.source), `immutable caching only for hashed asset folders, not ${rule.source}`);
  }
}

check(existsSync(join(ROOT, ".vercelignore")), "missing .vercelignore at the repo root");
check(!existsSync(join(WEB, "public", "config.json")), "web/public/config.json must not be committed (the build writes dist/config.json)");

if (problems.length) {
  console.error("Vercel config check failed:\n- " + problems.join("\n- "));
  process.exit(1);
}
console.log("Vercel config check passed (root services config and web/vercel.json agree; strict CSP; config.json and opening page built).");
