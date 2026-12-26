// Builds the opening reel (web/opening/src, see CONTRACT.md there) for production.
//
//   node scripts/build-opening.mjs                 -> public/opening/ (served at /opening/)
//   node scripts/build-opening.mjs --standalone F  -> one self-contained HTML file F
//   node scripts/build-opening.mjs --split DIR     -> the same page as separate, readable files
//                                                    (npm run build:opening:split -> ../frontend/)
//
// Split build: index.html (markup only) + css/*.css + js/*.js (one file per part, in load order) +
// js/vendor/three.min.js + fonts/. No CDN and no inline scripts, so it runs from any static server
// (from disk too, but then CORS blocks backend calls); on localhost it talks to the API on :8000
// and the agent on :8001.
//
// Hosted build (the default, part of `npm run build`): no inline scripts and no third-party
// origins, so the page runs under the same strict CSP as the dashboard (vercel.json, nginx.conf).
//   - Tailwind CSS is compiled here (pinned tailwindcss 3.4.17), not by the Play CDN at runtime.
//   - three.js r128 comes from the pinned npm package three@0.128.0, not from cdnjs.
//   - Fonts are self-hosted from pinned @fontsource packages, not from Google Fonts.
//   - The four JS parts go into one external file, each in its own strict-mode IIFE.
//   Asset file names carry a content hash, so /opening/assets/* can be cached as immutable.
//
// Standalone build: everything inlined except three.js (cdnjs, with Subresource Integrity) and
// the fonts (Google Fonts), so the single file also works when opened from disk.
import { createHash } from "node:crypto";
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import postcss from "postcss";
import tailwindcss from "tailwindcss";

const require = createRequire(import.meta.url);
const WEB = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const SRC = join(WEB, "opening", "src");
const HTML_PARTS = ["10-opening.html", "30-modals.html", "40-console.html"];
const JS_PARTS = ["00-core.js", "20-opening.js", "35-modals.js", "45-console.js", "47-live.js"];
const THREE_CDN = "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js";

// The theme the page was designed with (formerly an inline tailwind.config for the Play CDN).
const THEME = {
  extend: {
    colors: {
      ivory: "#F6F4EE", sand: "#DDD5C7", stone2: "#ECE8DF", ink: "#141413", char: "#262723",
      cobalt: "#2563EB", amber2: "#D97706", teal2: "#0D9488", verm: "#C43D2B",
    },
    fontFamily: {
      sans: ["Inter", "system-ui", "sans-serif"],
      display: ['"Space Grotesk"', "Inter", "sans-serif"],
      mono: ['"JetBrains Mono"', "ui-monospace", "monospace"],
    },
  },
};
// family -> [package, file prefix, weights] (latin subset, normal style: what the page uses)
const FONTS = [
  ["Inter", "@fontsource/inter", "inter", [400, 500, 600, 700, 800, 900]],
  ["JetBrains Mono", "@fontsource/jetbrains-mono", "jetbrains-mono", [400, 500, 600]],
  ["Space Grotesk", "@fontsource/space-grotesk", "space-grotesk", [500, 600, 700]],
];
const GOOGLE_FONTS = "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800;900&family=JetBrains+Mono:wght@400;500;600&family=Space+Grotesk:wght@500;600;700&display=swap";

function fail(message) {
  console.error(`build-opening: ${message}`);
  process.exit(1);
}

function read(name) {
  try {
    return readFileSync(join(SRC, name), "utf8").trim();
  } catch {
    return fail(`missing part: ${name}`);
  }
}

const hash = (data, n = 10) => createHash("sha256").update(data).digest("hex").slice(0, n);
const sri = (data) => "sha384-" + createHash("sha384").update(data).digest("base64");

const wrapJs = (n, text) => `/* ===== ${n} ===== */\n(function () {\n'use strict';\n${text}\n})();\n`;

function assemble() {
  const head = read("01-head.html");
  if (!head.includes("<!-- TG:ASSETS")) fail("01-head.html must contain the <!-- TG:ASSETS --> marker");
  if (/<script\b/i.test(head)) fail("01-head.html must not contain <script> (the build adds them)");
  const htmlParts = HTML_PARTS.map((n) => {
    const text = read(n);
    if (/<script\b/i.test(text)) fail(`${n}: HTML parts must not contain <script>`);
    if (/\son[a-z]+\s*=/i.test(text.replace(/<!--[\s\S]*?-->/g, ""))) fail(`${n}: inline event handlers are not allowed (CSP)`);
    return { name: n, text };
  });
  const html = htmlParts.map((p) => `<!-- ===== ${p.name} ===== -->\n${p.text}`);
  const jsParts = JS_PARTS.map((n) => {
    const text = read(n);
    if (/<\/?script\b/i.test(text)) fail(`${n}: JS parts must not contain <script> tags`);
    return { name: n, code: wrapJs(n, text) };
  });
  const js = jsParts.map((p) => p.code).join("\n");
  const ids = [...html.join("\n").matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]);
  const dupes = [...new Set(ids.filter((id, i) => ids.indexOf(id) !== i))];
  if (dupes.length) fail(`duplicate element ids: ${dupes.join(", ")}`);
  return { head, body: html.join("\n"), js, htmlParts, jsParts };
}

// "10-opening.html" -> "opening"; "00-core.js" -> "core"
const stem = (name) => name.replace(/^\d+-/, "").replace(/\.(html|js)$/, "");
// Move every <style> block of an HTML part into a CSS string; returns { html, css }.
function extractStyles(text) {
  const css = [];
  const html = text.replace(/<style>([\s\S]*?)<\/style>\s*/g, (_, body) => { css.push(body.replace(/^\n+|\s+$/g, "")); return ""; });
  return { html, css: css.join("\n\n") };
}

async function compileTailwind(body, js) {
  const config = { content: [{ raw: body, extension: "html" }, { raw: js, extension: "js" }], theme: THEME };
  const result = await postcss([tailwindcss(config)]).process("@tailwind base;\n@tailwind components;\n@tailwind utilities;\n", { from: undefined });
  // Light minification: drop comments and collapse whitespace (no extra dependency).
  return result.css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s*\n\s*/g, "\n").replace(/\n{2,}/g, "\n").trim() + "\n";
}

function page(head, assets, body, tail) {
  return [head.replace(/<!-- TG:ASSETS[^>]*-->/, assets), "<body>", body, tail, "</body>", "</html>", ""].join("\n");
}

async function buildHosted() {
  const { head, body, js } = assemble();
  const out = join(WEB, "public", "opening");
  const assetsDir = join(out, "assets");
  rmSync(out, { recursive: true, force: true });
  mkdirSync(join(assetsDir, "fonts"), { recursive: true });
  const emit = (name, ext, data) => {
    const file = `${name}.${hash(data)}.${ext}`;
    writeFileSync(join(assetsDir, file), data);
    return `/opening/assets/${file}`;
  };

  let fontsCss = "";
  for (const [family, pkg, prefix, weights] of FONTS) {
    const dir = join(dirname(require.resolve(`${pkg}/package.json`)), "files");
    for (const w of weights) {
      const src = join(dir, `${prefix}-latin-${w}-normal.woff2`);
      const data = readFileSync(src);
      const file = `${prefix}-${w}.${hash(data)}.woff2`;
      copyFileSync(src, join(assetsDir, "fonts", file));
      fontsCss += `@font-face{font-family:"${family}";font-style:normal;font-weight:${w};font-display:swap;src:url(fonts/${file}) format("woff2")}\n`;
    }
  }
  const three = readFileSync(join(dirname(require.resolve("three/package.json")), "build", "three.min.js"));
  const css = fontsCss + (await compileTailwind(body, js));
  const assets = [
    '<link rel="icon" type="image/svg+xml" href="/favicon.svg">',
    `<link rel="stylesheet" href="${emit("opening", "css", css)}">`,
    `<script src="${emit("three.r128", "js", three)}"></script>`,
  ].join("\n");
  const dashboardLink = '<a class="tgo-hbtn hidden md:inline-flex" href="/">Dashboard</a>';
  const html = page(head, assets, body.replace("<!-- TG:DASHBOARD-LINK -->", dashboardLink), `<script src="${emit("opening", "js", js)}"></script>`);
  if (/<script>(?!<\/script>)/i.test(html)) fail("hosted page must not contain inline scripts");
  writeFileSync(join(out, "index.html"), html);
  console.log(`build-opening: wrote ${out} (index.html ${(html.length / 1024).toFixed(0)} KiB, css ${(css.length / 1024).toFixed(0)} KiB, js ${(js.length / 1024).toFixed(0)} KiB)`);
}

async function buildStandalone(file) {
  const { head, body, js } = assemble();
  const three = readFileSync(join(dirname(require.resolve("three/package.json")), "build", "three.min.js"));
  const css = await compileTailwind(body, js);
  const assets = [
    '<link rel="preconnect" href="https://fonts.googleapis.com">',
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>',
    `<link href="${GOOGLE_FONTS}" rel="stylesheet">`,
    `<style>\n${css}</style>`,
    `<script src="${THREE_CDN}" integrity="${sri(three)}" crossorigin="anonymous" referrerpolicy="no-referrer"></script>`,
  ].join("\n");
  const html = page(head, assets, body.replace("<!-- TG:DASHBOARD-LINK -->", ""), `<script>\n${js}</script>`);
  mkdirSync(dirname(resolve(file)), { recursive: true });
  writeFileSync(resolve(file), html);
  console.log(`build-opening: wrote ${resolve(file)} (${(html.length / 1024).toFixed(0)} KiB, standalone)`);
}

function fontFiles() {
  const out = [];
  for (const [family, pkg, prefix, weights] of FONTS) {
    const dir = join(dirname(require.resolve(`${pkg}/package.json`)), "files");
    for (const w of weights) out.push({ family, weight: w, src: join(dir, `${prefix}-latin-${w}-normal.woff2`), file: `${prefix}-${w}.woff2` });
  }
  return out;
}

const SPLIT_README = `# TraceGuard frontend (standalone)

The TraceGuard opening reel and System Console as plain static files: HTML, CSS and JavaScript,
no build step and no CDN. It talks to the backend (the TraceGuard API and the incident agent)
over HTTP. The React dashboard lives in \`web/\`.

Generated by \`npm run build:opening:split\` in \`web/\` (web/scripts/build-opening.mjs) from
\`web/opening/src/\`. Do not edit these files by hand: edit the parts in \`web/opening/src/\` and
rebuild, so this folder, the hosted page (/opening/) and the single-file copy stay identical.

## Run it

\`\`\`bash
make up      # API on :8000 (plus Kafka, the kind cluster ...)
make agent   # incident agent on :8001
cd frontend && python -m http.server 5173
\`\`\`

Then open http://localhost:5173 and choose **System Console → 06 · Live TraceGuard**.

| file | what it is |
|---|---|
| \`index.html\` | markup only (opening reel, modals, System Console) |
| \`css/fonts.css\`, \`css/tailwind.css\` | self-hosted fonts and the compiled Tailwind utilities |
| \`css/base.css\`, \`css/opening.css\`, \`css/modals.css\`, \`css/console.css\` | the page's own styles, one file per part |
| \`js/vendor/three.min.js\` | three.js r128 (npm three@0.128.0) |
| \`js/core.js\` | shared runtime \`window.TG\`: state, API and agent base URLs, modals, toasts |
| \`js/opening.js\`, \`js/modals.js\`, \`js/console.js\` | the reel, the six modals, the simulated System Console |
| \`js/live.js\` | console view 06 · Live TraceGuard: real data from the API and the incident agent |

## Connecting to the backend

Opened from disk or from localhost, the page calls the TraceGuard API at \`http://localhost:8000\`
(\`/predict\`, \`/history\`, \`/health\`, \`/healthz\`) and the incident agent at \`http://localhost:8001\`
(\`/incidents\`, \`/approvals\`, \`/tasks\`). Start them with \`make up\` and \`make agent\`.
Other URLs: set them in the page (Backend bridge, and the Agent field in Live TraceGuard), or
define \`window.TRACEGUARD_API_URL\` / \`window.TRACEGUARD_AGENT_URL\` before \`js/core.js\` loads.
To configure a hosted copy with a file instead, add a \`config.json\` next to \`index.html\`
(\`{"apiBaseUrl": "https://…", "agentBaseUrl": "https://…"}\`) and change the
\`<meta name="traceguard-config" content="">\` tag in \`index.html\` to \`content="config.json"\`.

Each service must allow the page's origin (CORS, \`TG_CORS_ORIGINS\`). Serve the folder as shown
above rather than opening index.html from disk: a page from disk has the origin \`null\`, which a
strict CORS list rejects. Port 5173 is in the services' development CORS defaults.

Only view 06 shows live data. Everything else in the console is a labelled simulation.
`;

async function buildSplit(dir) {
  const { head, htmlParts, jsParts, body, js } = assemble();
  const out = resolve(dir);
  // Empty the folder rather than deleting it: on Windows a folder that is open elsewhere (a
  // terminal, a static server) cannot be removed, but its contents can.
  if (existsSync(out)) for (const e of readdirSync(out)) rmSync(join(out, e), { recursive: true, force: true });
  for (const d of ["css", "js/vendor", "fonts"]) mkdirSync(join(out, d), { recursive: true });

  const fonts = fontFiles();
  for (const f of fonts) copyFileSync(f.src, join(out, "fonts", f.file));
  writeFileSync(join(out, "css", "fonts.css"), fonts.map((f) =>
    `@font-face{font-family:"${f.family}";font-style:normal;font-weight:${f.weight};font-display:swap;src:url(../fonts/${f.file}) format("woff2")}`).join("\n") + "\n");
  writeFileSync(join(out, "css", "tailwind.css"), await compileTailwind(body, js));

  const headParts = extractStyles(head);
  writeFileSync(join(out, "css", "base.css"), headParts.css + "\n");
  const cssLinks = ["fonts", "tailwind", "base"];
  const bodyHtml = htmlParts.map((p) => {
    const { html, css } = extractStyles(p.text);
    if (css) { writeFileSync(join(out, "css", `${stem(p.name)}.css`), css + "\n"); cssLinks.push(stem(p.name)); }
    return `<!-- ===== ${p.name} ===== -->\n${html.trim()}`;
  }).join("\n").replace("<!-- TG:DASHBOARD-LINK -->", "");

  copyFileSync(join(dirname(require.resolve("three/package.json")), "build", "three.min.js"), join(out, "js", "vendor", "three.min.js"));
  const scripts = ['<script src="js/vendor/three.min.js"></script>'];
  for (const p of jsParts) {
    writeFileSync(join(out, "js", `${stem(p.name)}.js`), p.code);
    scripts.push(`<script src="js/${stem(p.name)}.js"></script>`);
  }
  copyFileSync(join(WEB, "public", "favicon.svg"), join(out, "favicon.svg"));
  // No config.json ships with this folder: tell core.js not to request one (see README).
  const assets = ['<meta name="traceguard-config" content="">',
    '<link rel="icon" type="image/svg+xml" href="favicon.svg">',
    ...cssLinks.map((n) => `<link rel="stylesheet" href="css/${n}.css">`)].join("\n");
  const html = page(headParts.html, assets, bodyHtml, scripts.join("\n"));
  if (/<style\b/i.test(html)) fail("split page must not contain <style> blocks");
  if (/<script>(?!<\/script>)/i.test(html)) fail("split page must not contain inline scripts");
  writeFileSync(join(out, "index.html"), html);
  writeFileSync(join(out, "README.md"), SPLIT_README);
  console.log(`build-opening: wrote ${out} (index.html + ${cssLinks.length} css + ${jsParts.length + 1} js files, split)`);
}

const i = process.argv.indexOf("--standalone");
const s = process.argv.indexOf("--split");
if (i >= 0) {
  const file = process.argv[i + 1];
  if (!file) fail("--standalone needs an output file");
  await buildStandalone(file);
} else if (s >= 0) {
  const dir = process.argv[s + 1];
  if (!dir) fail("--split needs an output directory");
  await buildSplit(dir);
} else {
  await buildHosted();
}
