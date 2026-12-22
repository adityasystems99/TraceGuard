// Checks the two Vercel configs (repo-root vercel.json and web/vercel.json) before deploying.
// The root one exists so importing the repository without "Root Directory = web" still builds
// the dashboard; both must send the same security headers and run the same build.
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

if (web && root && pkg) {
  check(isDeepStrictEqual(web.headers, root.headers), "vercel.json and web/vercel.json must have identical headers");
  check(isDeepStrictEqual(web.rewrites, root.rewrites), "vercel.json and web/vercel.json must have identical rewrites");
  check(web.buildCommand === "npm run build:vercel", 'web/vercel.json buildCommand must be "npm run build:vercel"');
  check(root.buildCommand === "npm run build:vercel --prefix web", 'vercel.json buildCommand must be "npm run build:vercel --prefix web"');
  check(web.installCommand === "npm ci" && root.installCommand === "npm ci --prefix web", "install must use npm ci (lockfile)");
  check(web.outputDirectory === "dist" && root.outputDirectory === "web/dist", "outputDirectory must be dist / web/dist");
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
console.log("Vercel config check passed (root and web/vercel.json agree; strict CSP; config.json and opening page built).");
