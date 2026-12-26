# TraceGuard web dashboard

Static Vite + React + TypeScript app. It shows a **recorded run** (real exports from `results/`
and `data/`, labelled "RECORDED RUN"), an optional **live mode** that polls a running TraceGuard
API, and an **opening reel** at `/opening/` (an animated tour with a simulated, clearly labelled
console). Nothing here needs a backend to load.

```bash
npm ci
npm run dev            # http://localhost:5173 (proxies /api -> :8000, /agent -> :8001)
npm run lint
npm run build          # opening page + type check + Vite build -> dist/
npm run build:vercel   # build + dist/config.json (what Vercel runs)
npm run check:vercel   # checks vercel.json (root and web/) agree and the CSP stays strict
```

Refresh the recorded data from the repository root:
`.venv/Scripts/python scripts/export_dashboard_data.py --run full`

## Deploy on Vercel

Both import styles work:

| Import | Settings |
|---|---|
| **Root Directory = `web`** (recommended) | Nothing else: `web/vercel.json` sets Vite, `npm ci`, `npm run build:vercel`, output `dist`. |
| Repository root | Nothing else: `/vercel.json` uses [Vercel services](https://vercel.com/docs/services) (beta): one service `web` (root `web/`, Vite, same build, output `dist`), public at `/` through the catch-all rewrite. `/.vercelignore` uploads only `web/`. |

The root services config has no bindings: the dashboard calls the API and the agent from the
browser (URLs from `config.json`), and bindings only reach server-side code. The backends stay
on Kubernetes: their Kafka consumers, model files and kubectl approvals do not fit Vercel.

Use Node 24 (`engines` in `package.json`; set it in Project Settings → Node.js Version).

Optional environment variables (**build-time**: redeploy after changing them). Both must be
`https://` URLs (the build fails otherwise), because an http API is blocked as mixed content:

| Variable | Meaning |
|---|---|
| `VITE_API_URL` | Public URL of the TraceGuard API for the Live tab, e.g. a `cloudflared` tunnel. The API sends CORS headers; `TG_CORS_ORIGINS` can limit them to your Vercel domain. |
| `VITE_AGENT_URL` | Public URL of the incident agent (Incidents tab live mode). |

Without them the site opens in **Recorded mode**; the Live tab has a box to paste an API URL.
The backend (Kafka, predictor, PostgreSQL, agent) cannot run on Vercel.

### What the build produces

- `dist/config.json`: written by `scripts/write-static-config.mjs` from the variables above. The
  Docker image does not use it (the deployment mounts its own, schema in
  `public/config.example.json`).
- `dist/opening/`: the opening reel, built from `opening/src/` by `scripts/build-opening.mjs`.
  Tailwind CSS is compiled at build time; three.js and the fonts come from pinned npm packages.
  No inline scripts and no third-party origins, so it runs under the strict CSP.
  `npm run build:opening:standalone` writes one self-contained HTML file instead
  (`../opening/traceguard_opening.html`).
- `dist/404.html`, `dist/robots.txt`.

### Headers and caching

`vercel.json` sends a strict Content-Security-Policy (`script-src 'self'`, no eval, no framing),
`nosniff`, `Referrer-Policy`, `Permissions-Policy`, and COOP on every response; hashed files
under `/assets/` and `/opening/assets/` are cached for a year (`immutable`); `config.json` is
`no-cache`. The `web` service in the root `vercel.json` must carry identical headers and rewrites:
`npm run check:vercel` enforces it (and that no build key sits at the top level, the catch-all
rewrite comes last, and every binding names another service).
The one deliberately broad directive is `connect-src ... https:` so a Live-mode API on any https
origin works; narrow it to your API's origin if you only use one.

## Layout

`src/` app (`config.ts` runtime config, `http.ts` calls with timeouts, `data.ts` recorded data),
`public/data/` recorded exports, `opening/src/` opening reel parts (see `CONTRACT.md` there),
`scripts/` build helpers, `Dockerfile` + `nginx.conf` for the Kubernetes image.
