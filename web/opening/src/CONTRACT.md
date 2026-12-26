# TraceGuard opening + console — build contract

Built by `web/scripts/build-opening.mjs` from the parts in this folder (`web/opening/src/`):
`npm run build` writes the hosted page to `web/public/opening/` (served at `/opening/`, external
hashed assets, no inline scripts); `npm run build:opening:standalone` writes the single file
`opening/traceguard_opening.html`; `npm run build:opening:split` writes the same page as separate files
to `frontend/` at the repository root (index.html, css/, js/, fonts/). CI rebuilds both committed
copies and fails if they differ from these parts. Order:

```
01-head.html          (OWNER: lead)   <!doctype>, <head>, <!-- TG:ASSETS --> marker, shared base CSS
<body>
10-opening.html       (OWNER: opening agent)   opening page markup (+ its own <style> if needed)
30-modals.html        (OWNER: modals agent)    the 6 modals (+ its own <style>)
40-console.html       (OWNER: console agent)   #tgSystemApp markup (+ its own <style>)
<div id="tgToast"> ... (part of the markup, see below)
<script> 00-core.js   (OWNER: lead)   window.TG core runtime
<script> 20-opening.js  (OWNER: opening agent)
<script> 35-modals.js   (OWNER: modals agent)
<script> 45-console.js  (OWNER: console agent)
<script> 47-live.js     (OWNER: lead)   console view 06 · Live TraceGuard: REAL API + agent data
</body></html>
```

Each JS part is wrapped by the build in its own `(function(){ 'use strict'; ... })();` IIFE (one
external file in the hosted build, inline scripts in the standalone file). No inline event
handlers (`onclick=`): the build rejects them, because the CSP forbids them. Do NOT declare globals except through `window.TG`. Do not include `<script>` or `<style>`
wrappers in .js parts. HTML parts MAY contain `<style>` blocks (scoped by your own id/class
prefixes) but no `<script>`.

Stack (added by the build at the TG:ASSETS marker): Tailwind CSS 3.4.17 compiled at build time
with the theme in build-opening.mjs (colors below), Three.js r128 (`window.THREE`, npm three@0.128.0),
fonts Inter, Space Grotesk, JetBrains Mono (self-hosted from @fontsource in the hosted build). Tailwind font families: `font-sans` = Inter, `font-display` = Space
Grotesk, `font-mono` = JetBrains Mono. Use only standard Tailwind classes (duration-300 etc).

## Palette (Tailwind color names + CSS vars, defined in 01-head.html)

| role | hex | tailwind | css var |
| --- | --- | --- | --- |
| Gallery Ivory | #F6F4EE | `ivory` | `--tg-ivory` |
| Warm Sand | #DDD5C7 | `sand` | `--tg-sand` |
| Stone Band | #ECE8DF | `stone2` | `--tg-stone` |
| Obsidian Ink | #141413 | `ink` | `--tg-ink` |
| Deep Charcoal | #262723 | `char` | `--tg-char` |
| Observability (Cobalt) | #2563EB | `cobalt` | `--tg-obs` |
| Predictive (Amber) | #D97706 | `amber2` | `--tg-pred` |
| Distributed (Teal) | #0D9488 | `teal2` | `--tg-dist` |
| Incident (Vermilion) | #C43D2B | `verm` | `--tg-inc` |

Shared CSS classes in 01-head.html (use them; do not redefine):
- `.domain-gradient-bar` — `linear-gradient(90deg,#2563EB 0%,#D97706 33%,#0D9488 66%,#C43D2B 100%)`
- `.hairline` 1px ink/12% border; `.tg-eyebrow` mono 11px uppercase tracking-[.18em];
- `.tg-btn` base button (inline-flex, h-10, px-4, 13px, font-medium, rounded-full, transition
  transform/opacity/colors only); variants `.tg-btn-ink` (ink bg, ivory text), `.tg-btn-verm`,
  `.tg-btn-teal`, `.tg-btn-ghost` (hairline border, transparent), `.tg-btn-ghost-dark` (for
  charcoal backgrounds).
- `.tg-pill` small rounded-full mono 11px uppercase label.
- `.tg-card-white` solid #FFFFFF card with `box-shadow: 0 1px 2px rgba(20,20,19,.06), 0 8px 24px rgba(20,20,19,.06)` (NO backdrop-filter anywhere inside #filmStrip).
- `.tg-modal` / `.tg-modal-panel` / `.tg-modal-backdrop` — modal shell (see Modals below).
- `.tg-code` — dark obsidian code block (ink bg, ivory/80 text, JetBrains Mono 12px, overflow auto).
- `.sr-only` from Tailwind.
- `.no-scrollbar` hides scrollbars.

## Z-index layers

| layer | z |
| --- | --- |
| opening page (header, filmStrip stage, transport bar) | z-40 and below |
| System Console `#tgSystemApp` | `z-[48]` fixed inset-0 |
| modals `.tg-modal` | `z-50` |
| toast `#tgToast` | `z-[60]` |

## Shared runtime: `window.TG` (00-core.js, written by lead — read it, do not edit)

```
TG.domains            // array of 4 domain objects, index 0..3:
  { key:'obs'|'pred'|'dist'|'inc', num:'01', name, short, color:'#2563EB', tw:'cobalt',
    eyebrow, description, stack:[...tags], sampleTrace:{...} }   // shared copy for all parts
TG.state              // { nodeId, userName, apiUrl, token, clusterId, health:'unknown'|'up'|'down'|'simulated'|'none' (no backend configured),
                      //   lastJob:null|job, jobs:[job...] }
TG.util.esc(str)      // HTML-escape for ANY user/dynamic text inserted via innerHTML
TG.util.copy(text)    // hidden <textarea> + document.execCommand('copy'); returns boolean; also tries navigator.clipboard
TG.util.store.get(key, fallback) / .set(key, value)   // try/catch localStorage, JSON
TG.util.clamp(v,a,b), TG.util.lerp(a,b,t), TG.util.smoothstep(e0,e1,x)
TG.util.damp(current, target, lambda, dt)  // current + (target-current)*(1-Math.exp(-lambda*dt))
TG.util.dpr()         // Math.min(window.devicePixelRatio||1, 1.75)
TG.util.rand(min,max), TG.util.id(prefix,len)  // 'tg-node-' + 8 hex chars etc
TG.util.fmtTime(sec)  // '00:07.3'
TG.util.json(obj)     // pretty JSON string with 2-space indent
TG.util.on(el, type, fn, opts)   // addEventListener helper; scroll/wheel/touchstart/pointermove are forced passive
TG.bus.on(evt, fn) / off(evt, fn) / emit(evt, payload)
TG.setState(patch)    // merges into TG.state, persists nodeId/userName/apiUrl/clusterId, emits 'state:changed'
TG.jobs.add(job)      // unshift into TG.state.jobs (max 50), sets lastJob, emits 'jobs:changed'
                      // job = { id:'job_xxxxxxxx', mode:'LIVE'|'SIMULATED'|'BOOT', status:'completed'|'failed',
                      //         http:200|null, domains:['obs',...], cluster, startedAt:Date.now(), durationMs, endpoint, response:{...} }
TG.api.base()         // API base URL: window.TRACEGUARD_API_URL > stored > /config.json apiBaseUrl > localhost:8000 on a local page > '' (none)
TG.api.configured()   // base() !== ''; when false, ping()/start() send nothing and resolve {ok:false, error:'No backend configured…'}
TG.api.setBase(url)   // '' when saved (empty clears), else an error message (bad URL, credentials, http from an https page)
TG.api.url()          // {base}/v1/work/start: a PROPOSED contract, not implemented by this repository's API ('' without a base)
TG.api.healthUrl()    // {base}/healthz: the real TraceGuard API liveness route
TG.api.curl(body)     // cURL preview string for POST to url() (includes Authorization header placeholder if token set: 'Bearer ****')
TG.api.fetchSpec(body)// fetch() code snippet string
TG.api.buildBody(domains, clusterId) // canonical request JSON object
TG.api.ping()         // Promise<{ok, status, ms, error}> GET healthUrl with 3 s AbortController timeout; sets TG.state.health, emits 'health:changed'
TG.api.start(body, {timeoutMs}) // Promise<{ok, status, ms, json, error}> POST with AbortController timeout (default 8 s), Bearer token if set
TG.api.simulate(body) // Promise resolving after ~900 ms to a realistic SIMULATED response object
TG.api.checkBase(url) // '' when url is a usable http(s) base, else a message (shared by API and agent)
TG.api.loadConfig()   // fetches /config.json (apiBaseUrl, agentBaseUrl); <meta name="traceguard-config" content="URL"> changes
                      // the URL and content="" skips it (the frontend/ build ships no config.json)
TG.agent.base()       // incident agent base URL: window.TRACEGUARD_AGENT_URL > stored > /config.json agentBaseUrl > localhost:8001 on a local page > ''
TG.agent.setBase(url) // '' when saved (empty = back to the default), else an error message
TG.live               // registered by 47-live.js: { poll(), state() }. Reads /predict, /health, /history (API) and
                      // /incidents, /approvals?status=pending, /tasks?status=open (agent); posts decisions.
                      // Reads: 5 s timeout, 2 retries with exponential backoff + jitter, per-base circuit breaker
                      // (3 failed polls -> 15 s pause). Writes: 10 s timeout, never retried (the agent returns 409 on a repeat).
TG.toast(message, kind)  // kind: 'info'|'ok'|'warn'|'err'; non-blocking bottom-right banner (#tgToast)
TG.modal.open(id) / close(id) / closeAll() / isOpen()  // generic modal shell behaviour:
                      // toggles .is-open on #id, aria-hidden, focus first focusable, Esc closes top modal,
                      // click on [data-modal-close] or .tg-modal-backdrop closes; emits 'modal:open'/'modal:close' {id}
TG.loop.suspend(reason) / resume(reason) / active()   // reasons: 'export','console','hidden'.
                      // The opening agent's rAF loop must check TG.loop.active() every frame and skip
                      // WebGL/dandelion rendering + scroll work when false (keep rAF running cheaply or stop and
                      // restart on 'loop:resume'). Emits 'loop:suspend'/'loop:resume'.
TG.consoleApp         // registered BY THE CONSOLE AGENT: { open(view), close(), isOpen(), view() }.
                      // view: 'overview'|'obs'|'pred'|'dist'|'inc'|'jobs'|'live'. view() = current view, null when closed.
                      // Others call TG.openConsole(view)
TG.openConsole(view)  // core helper: closes all modals, calls TG.consoleApp.open(view) if registered
TG.opening            // registered BY THE OPENING AGENT: { jumpToProgress(p), jumpToBox(i), replay(), playReel(), pauseReel() }
```

Events on TG.bus:
`state:changed`, `jobs:changed` (payload jobs), `health:changed` (payload health),
`work:completed` (payload job; emitted by the modals agent after a LIVE or SIMULATED run),
`modal:open` / `modal:close` ({id}), `loop:suspend` / `loop:resume` ({reason}),
`console:open` / `console:close` (console agent emits), `console:view` ({view}, on every view change),
`live:changed` ({api, agent} connection states, emitted by 47-live.js), `incident:changed` (console internal).

A BOOT job (mode 'BOOT', id 'job_boot0001') is added by core at load so history is never empty.

## Modals (owned by modals agent; markup in 30-modals.html)

Six separate sibling elements, each `<div id="..." class="tg-modal" role="dialog" aria-modal="true" aria-hidden="true" aria-labelledby="...">`
containing `<div class="tg-modal-backdrop" data-modal-close></div>` and `<div class="tg-modal-panel ...">`.
IDs: `#signinModal`, `#loginModal`, `#exploreModal`, `#startModal`, `#workModal`, `#exportModal`.
Other parts open them only via `TG.modal.open('workModal')` etc. Buttons anywhere may also use
`data-open-modal="workModal"` — core delegates clicks on `[data-open-modal]` to TG.modal.open.
Buttons with `data-open-console="overview"` (any view key) call TG.openConsole(view) — core delegates.
The export modal must call `TG.loop.suspend('export')` on open and `TG.loop.resume('export')` on close.

## Opening page IDs the other parts rely on (owned by opening agent)

- `#tgOpening` wrapper of the whole opening page (console hides it with `hidden`/`aria-hidden` while open? NO —
  console agent toggles `document.documentElement.classList.add('tg-console-open')`; 01-head CSS hides
  `#tgOpening` and locks body scroll under that class).
- Finale "Start the Work" bar elements: `#workStatusLabel` (text), `#workCurlPreview` (code), buttons with
  `data-open-modal="workModal"`. The opening agent updates them on `work:completed`, `state:changed`, `health:changed`.
- The finale "Start TraceGuard" CTA opens `#startModal` (data-open-modal="startModal").
- Gateway cards open `#signinModal`, `#loginModal`, `#exploreModal`.

## Console (owned by console agent; markup in 40-console.html)

`<section id="tgSystemApp" class="fixed inset-0 z-[48] hidden ...">` — the console agent shows/hides
it, adds `tg-console-open` to <html>, calls `TG.loop.suspend('console')`/`resume('console')`, emits
`console:open`/`console:close`. All console DOM ids prefixed `tgc` (e.g. `#tgcNav`, `#tgcViewOverview`).

## Honesty rules (project rule: never invent numbers)

- Views 00-05 of the console are a SIMULATION. Show a visible `SIMULATED` pill in the console command
  bar and a caption "Simulated telemetry" on charts. No claim that they are live data.
- View 06 (Live TraceGuard, 47-live.js) shows ONLY data from the real API and agent; the command-bar pill
  reads `Live data` there. An unreachable service leaves its panels empty with the reason; nothing is
  filled in. Agent briefs show their planner: `Deterministic planner · no LLM` or `LLM planner (Claude)`,
  never the LLM label for deterministic output. Mitigations are labelled as untested suggestions.
- The opening finale impact strip uses ONLY these measured numbers (from RESULTS.md, Online Boutique
  in a kind cluster): `0.569` "Test AUPRC — call-graph Transformer (vs 0.349 static SLO rule)" (Observability),
  `60 s` "Median warning lead before an SLO incident (test, capped by the horizon)" (Predictive),
  `51` "Chaos Mesh fault episodes across 11 microservices, 8.0 h of traces" (Distributed),
  `67%` "Test SLO incidents warned before the breach" (Incident). Add a small source line:
  "Measured on Online Boutique in a local kind cluster · see RESULTS.md".
- Mitigation playbooks are simulated actions; label them as such.

## Performance rules (all parts)

- During scroll/rAF animate ONLY transform, opacity, clip-path. Never read layout (offsetTop,
  offsetHeight, getBoundingClientRect) inside an animation frame — measure on load/resize only.
- No backdrop-filter inside #filmStrip. Canvas/WebGL DPR via TG.util.dpr().
- dt clamp: `dt = Math.min(0.05, dt)`; smoothing via TG.util.damp.
- Passive listeners for scroll, wheel, touchstart, pointermove (TG.util.on enforces it).
- No duplicate listeners: bind once at init. No console errors. No horizontal overflow at 360 px+.
- Escape every dynamic string inserted via innerHTML with TG.util.esc.
