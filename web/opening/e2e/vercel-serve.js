// Minimal local emulation of Vercel static hosting for verification only:
// serves <dir>, applies vercel.json "headers" (path-to-regexp style "(.*)" groups),
// "cleanUrls" and "trailingSlash", directory index.html, and a 404.html if present.
// Usage: node vercel-serve.js <distDir> <vercel.json> <port>
const http = require('http');
const fs = require('fs');
const path = require('path');

const [dirArg, cfgPath, portArg] = process.argv.slice(2);
const dir = path.resolve(dirArg);
const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
const port = Number(portArg || 4173);
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon', '.txt': 'text/plain', '.md': 'text/markdown', '.woff2': 'font/woff2', '.mp4': 'video/mp4', '.webmanifest': 'application/manifest+json', '.xml': 'application/xml' };

function toRegex(source) {
  // Vercel sources: path-to-regexp. Support literal paths, "(.*)"-style groups and ":name*".
  let re = '';
  for (let i = 0; i < source.length; i++) {
    const c = source[i];
    if (c === '(') { const j = source.indexOf(')', i); re += source.slice(i, j + 1); i = j; continue; }
    if (c === ':') { const m = /^:(\w+)(\*)?/.exec(source.slice(i)); re += m[2] ? '(.*)' : '([^/]+)'; i += m[0].length - 1; continue; }
    re += c.replace(/[.+?^${}|[\]\\]/g, '\\$&');
  }
  return new RegExp('^' + re + '$');
}
const rules = (cfg.headers || []).map((h) => ({ re: toRegex(h.source), headers: h.headers }));

function resolve(urlPath) {
  const safe = path.normalize(decodeURIComponent(urlPath)).replace(/^([/\\])+/, '');
  const full = path.join(dir, safe);
  if (!full.startsWith(path.resolve(dir))) return null;
  const tries = [full];
  if (cfg.cleanUrls) tries.push(full + '.html');
  tries.push(path.join(full, 'index.html'));
  for (const t of tries) { try { if (fs.statSync(t).isFile()) return t; } catch { /* next */ } }
  return null;
}

http.createServer((req, res) => {
  const u = new URL(req.url, 'http://x');
  let p = u.pathname;
  const applied = {};
  for (const r of rules) if (r.re.test(p)) for (const h of r.headers) applied[h.key] = h.value;
  if (cfg.cleanUrls && p.endsWith('.html')) { res.writeHead(308, { Location: p.slice(0, -5) || '/' }); return res.end(); }
  if (cfg.trailingSlash === false && p.length > 1 && p.endsWith('/')) { res.writeHead(308, { Location: p.slice(0, -1) }); return res.end(); }
  const file = resolve(p);
  for (const [k, v] of Object.entries(applied)) res.setHeader(k, v);
  if (!file) {
    const nf = path.join(dir, '404.html');
    res.statusCode = 404;
    if (fs.existsSync(nf)) { res.setHeader('Content-Type', TYPES['.html']); return res.end(fs.readFileSync(nf)); }
    return res.end('404');
  }
  res.setHeader('Content-Type', TYPES[path.extname(file)] || 'application/octet-stream');
  res.end(fs.readFileSync(file));
}).listen(port, () => console.log(`vercel-serve ${dir} on http://127.0.0.1:${port}`));
