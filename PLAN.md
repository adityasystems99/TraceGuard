# TraceGuard — Plan

## STATUS
- **Current phase:** phase 13 deployment preparation.
- **Last completed:** phase 12. `make eval` writes `results/eval/report.md` + `.json`
  (per-incident lead buckets recomputed from saved scores and checked against the recorded
  counts; root-cause rules; agent metrics from the recorded live incidents; RefundGuard). It
  runs from an empty `results/eval` and in a fresh clone without `data/` (data parts marked
  skipped). The dashboard has a Results tab. README, RESULTS, INTERVIEW_NOTES and DECISIONS
  are updated from those files.
- **Since then (2026-12-17):** the dashboard opens on a "Control room" page (live API or a
  recorded demo run; honest loading/disconnected/stale/warming states; risk timeline with
  alerts, breaches and injected faults). Checked with `npm run build`, `npm run lint` and
  headless-browser renders (recorded, alert, live, disconnected, 390 px mobile). Build, lint,
  ruff and pytest (107 passed) re-run 2026-12-19.
- **Local deployment (2026-12-21):** the chart is deployed and verified on `kind-traceguard`
  (release `traceguard`, namespace `traceguard`; dev Kafka/PostgreSQL in `traceguard-deps`). Two chart
  bugs found and fixed (float env value, web gateway config path). See docs/LOCAL_KIND.md.
- **Production preparation (2026-12-21), verdict: PREPARED, not deployment-ready, not
  production-ready.** Readiness gate rewritten in Python with a PowerShell wrapper
  (`scripts/prod-readiness.ps1`; cluster identity, values file, render guards, images, Secret
  names/keys/types, OIDC/Kafka/ingress settings); Secret helper hardened (local-cluster refusal,
  `-ExpectedServer`, ACL temp dir, no manifests on disk, server-side apply, PostgreSQL TLS check,
  `-DryRun`); chart refuses plaintext Kafka and http issuer/CORS in prod and has a values schema;
  CI runs the same `scripts/ci/helm-checks.sh`. Observed locally: ruff clean, pytest 413 passed /
  44 skipped, helm-checks.sh 0 failures (kubeconform strict 0 invalid, 0 skipped), PowerShell
  helper tests pass on 5.1, ShellCheck clean, both images build. Not run: the CI workflow on
  GitHub, pwsh 7, the Secret helper's real apply path, anything against a production cluster.
  Image scans (update 2026-12-22): both images now pass the HIGH/CRITICAL gate. kubectl was removed
  from the API image (main), and the web image installs Alpine's nginx 1.30.9-r0 (branch
  fix/dashboard-nginx-alpine-security, merged into feat/vercel-production-ready); local Trivy 0.77.0
  with the CI flags: 0 findings in both. Details in docs/DEPLOYMENT.md. gitleaks (full history) clean.
- **Vercel front end (2026-12-22, phase 14):** the dashboard and the opening reel deploy to Vercel
  with no manual settings (Root Directory = `web`, or the repo root via `/vercel.json`). The Vercel
  build writes `dist/config.json`, builds the opening page without CDNs or inline scripts (strict
  CSP unchanged), and splits the bundle. Checked locally: lint, `npm test`, `check:vercel`, the exact
  `build:vercel` command, and the output served with the `vercel.json` headers in headless Chrome.
  Not done: a real Vercel deployment (no account here). The backend cannot run on Vercel.
  Since 2026-12-26 the root `/vercel.json` uses Vercel services (beta): one public service `web` at
  `/`, no bindings (task 14.8); `web/vercel.json` is unchanged.
- **Next:** the owner supplies the inputs in docs/DEPLOYMENT.md; then the gate, approval, Secrets,
  push, install, smoke tests. Separately, the gates in PRODUCTION_READINESS.md (load/failover
  tests, backup/restore drill, predictor scaling decision) must pass before "production-ready".
- **Blockers:** predictor scaling decision (active-active needs a redesign, SCALABILITY_PLAN.md);
  load/failover tests; PostgreSQL backup/restore drill; production cluster access/context, approved registry and (if private) credentials,
  Kafka bootstrap/SASL credentials and CA details, PostgreSQL TLS URL, OIDC issuer/audience,
  production DNS/TLS or cert-manager details. Do not push to an unapproved registry. The local
  kind cluster is for local verification only (see docs/LOCAL_KIND.md), never a production substitute.
- **Local environment:** Helm 3.16.4 exists at `C:\Users\KIIT\bin\helm.exe`; Docker Desktop is
  installed and was started without elevation; both configured loopback kind contexts are
  reachable but neither is verified as production. Helm lint/render, kubeconform, local image
  builds, pytest, and Ruff passed. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for commands.
- **Note:** the original brief file was empty. docs/BRIEF.md is rebuilt from the kickoff instructions.

---

## Phase 0 — Setup
- [x] 0.1 CLAUDE.md, docs/BRIEF.md, PLAN.md, docs/DECISIONS.md, .gitignore, first commit — *done when* `git log` shows the commit on `main`.
- [x] 0.2 Machine check + tool install (helm, make, Python 3.12 venv) — *done when* `helm version`, `make --version`, `.venv/Scripts/python -V` all work and the hardware is recorded in CLAUDE.md.
- [x] 0.3 Pinned Python deps (`requirements.in` → `requirements.lock`) + package skeleton — *done when* `python -c "import torch, sklearn, confluent_kafka, fastapi"` succeeds in the venv.

## Phase 1 — Platform (traces flowing)
- [x] 1.1 kind cluster `traceguard` (config in `deploy/kind/`) — *done when* `kubectl get nodes` shows Ready.
- [x] 1.2 Compose stack: Kafka (KRaft), Jaeger, Prometheus, Grafana on the `kind` network — *done when* all containers are healthy and Kafka lists topic `otlp_spans`.
- [x] 1.3 OpenTelemetry Collector in kind → Jaeger + Kafka — *done when* the collector pod is Running with no export errors in its logs.
- [x] 1.4 Online Boutique with tracing enabled + loadgenerator — *done when* every pod is Running and Jaeger lists ≥5 services with traces.
- [x] 1.5 Spans arrive in Kafka — *done when* a test consumer decodes ≥1000 OTLP spans from `otlp_spans`.

## Phase 2 — Fault injection + collection
- [x] 2.1 Kafka consumer → 10 s window aggregates per service and per call edge → Parquet — *done when* 2 minutes of running gives ≥10 windows (12 was impossible: startup + 20 s lateness; got 10 contiguous windows, 7 services, 14 edges) with non-zero counts for ≥5 services.
- [x] 2.2 Fault injector (ramping faults, ground-truth JSONL log, cleanup on exit) — *done when* each fault type, injected once, visibly changes frontend latency/errors in the aggregates, and its log entry has start/end times.
- [x] 2.3 Collection orchestrator (consumer + schedule of normal periods and faults) — *done when* a SHORT run (≈30 min) finishes and produces windows + a fault log. ✔ 6 episodes, all 5 types.
- [x] 2.4 FULL collection run in the background (log to `logs/`) — *done when* ≥6 h of windows exist and include every fault type.

## Phase 3 — Dataset
- [x] 3.1 Feature tensor `[time, service, feature]` + call-graph adjacency from spans — *done when* shapes are checked by a unit test.
- [x] 3.2 Labels: failure = frontend SLO breach (thresholds from normal data); target = breach within horizon H and not already breaching — *done when* unit tests cover the label edge cases.
- [x] 3.3 Time-based train/val/test splits with gaps + held-out unseen-fault-type test set — *done when* a test asserts no overlap or leakage and the gaps hold.
- [x] 3.4 Dataset report (`results/full/dataset_report.md` + plots) — *done when* the report shows counts, class balance, fault breakdown, example timelines.

## Phase 4 — Models
- [x] 4.1 Evaluation module: PR-AUC, ROC-AUC, F1@threshold chosen on val, false alarms/hour, lead time per fault episode — *done when* unit-tested on toy inputs.
- [x] 4.2 Baselines: static thresholds, Isolation Forest — *done when* results JSON exists for val/test/unseen.
- [x] 4.3 LSTM and GRU — *done when* trained (short then full) with results JSON.
- [x] 4.4 Call-graph Transformer: masked-reconstruction pre-training → fine-tuning — *done when* results JSON exists.
- [x] 4.5 Ablations: no pre-training, no call-graph attention (full attention) — *done when* results JSON exists.
- [x] 4.6 Results table + plots (`results/`, `docs/figures/`) from one script — *done when* `make results` regenerates the table from JSON.

- [x] 4.7 Extra metrics: time-to-failure error (TTF regression head vs a naive baseline), root-cause ("downstream risk") accuracy of the suspected service vs the fault-log target, per-model inference latency and training time — *done when* they appear in the results JSON and table.

## Phase 5 — Serving + demo
- [x] 5.1 FastAPI service: Kafka consumer thread → rolling windows → model; `/health`, `/predict`, `/metrics` — *done when* tests pass and the live container answers all 3 endpoints.
- [x] 5.2 Inference latency measured — *done when* p50/p95 latency is written to `results/latency.json`.
- [x] 5.3 Grafana dashboard (failure probability, alert threshold, frontend p95 / error rate, suggested mitigation) — *done when* provisioned automatically and shows live data.
- [x] 5.4 `make up` from a clean clone; `make demo` injects a fault and the alert fires before the SLO breach — *done when* a real demo run logs alert time < breach time.

## Phase 6 — Quality + docs
- [x] 6.1 Unit tests for collect/data/models/serve; ruff clean — *done when* `make test` and `make lint` pass.
- [x] 6.2 GitHub Actions CI (lint + tests on CPU, no cluster) — *done when* the workflow passes locally via the same commands (and on GitHub if a remote exists).
- [x] 6.3 README.md (problem, Mermaid diagram, quickstart, results, limitations, future work) — *done when* written with numbers taken from `results/`.
- [x] 6.4 RESULTS.md (real numbers, plots, honest analysis, 4 resume bullets) — *done when* every number traces back to a results file.
- [x] 6.5 docs/INTERVIEW_NOTES.md (every design choice explained simply) — *done when* it covers every component and each concept named in the code.
- [x] 6.6 Final secret scan + clean-clone check — *done when* no secrets are found and `make up` works from a fresh clone.

## Phase 7 — Vercel dashboard (web/)
- [x] 7.1 Vite + React + TS app with pinned deps (package-lock) and vercel.json — *done when* `npm run build` succeeds.
- [x] 7.2 Export script `scripts/export_dashboard_data.py` → `web/public/data/*.json` from real results/runs (labelled "recorded") — *done when* the JSON is generated from results files only.
- [x] 7.3 Pages: overview + architecture, per-service risk, fault timeline vs alerts, model comparison, interview notes — *done when* each renders with recorded data in a browser.
- [x] 7.4 Live mode: `VITE_API_URL` → polls `/predict` + `/health` (CORS enabled on the API) — *done when* it shows live predictions from the local API.
- [x] 7.5 Deploy docs (README section) — *done when* the steps to deploy on Vercel are written and the build output is verified locally.

## Phase 8 — Predictor upgrades (build plan "Phase 3")
- [x] 8.1 Alert policy: threshold + hysteresis + dedup → one incident id per incident; unit-tested — *done when* tests show a flickering score yields one alert and a gap re-arms it.
- [x] 8.2 Ranked root-cause suspects (top-3 with scores) and top signals in every prediction — *done when* unit-tested and present in `/predict`.
- [x] 8.3 Publish `traceguard.risk` (every window) and `traceguard.alerts` (on incident open/close) to Kafka, with retries; `/healthz`, `/readyz`, model version + mode in `/metrics` — *done when* a consumer reads both topics from the live API.
- [x] 8.4 Fallback detector: if the bundle fails to load or inference throws, a static SLO-proximity rule takes over and alerts are marked `fallback` — *done when* a test with a broken bundle still produces alerts marked fallback.
- [x] 8.5 Live check — *done when* during `make demo` an alert appears on `traceguard.alerts` before the SLO incident.

## Phase 9 — Incident agent (build plan "Phase 4")
- [x] 9.1 Typed read-only tools (Pydantic in/out): risk, root-cause ranking, traces (Jaeger), metrics (Prometheus), logs (kubectl logs; no Loki), deploys/config changes (k8s rollout history), describe, runbook search, service owner — *done when* each is unit-tested with recorded responses.
- [x] 9.2 Approval-gated tools (scale, rollback) that only run after an approval recorded via the API/UI — *done when* a test proves nothing executes before approval and a rejected action never executes.
- [x] 9.3 Agent loop with limits + IncidentBrief schema + evidence verifier + SQLite audit log; LLM planner (Anthropic SDK, mocked in tests) and a deterministic planner fallback — *done when* tests with a mocked LLM pass, including invalid-output retry → fallback and unsupported-claim removal.
- [x] 9.4 Live check — *done when* during a chaos run the agent (deterministic planner) posts a brief naming the injected service with evidence ids.

## Phase 10 — Workflows + MCP (build plan "Phase 5")
- [x] 10.1 Customer notices per affected segment (template + LLM option), rate-limited, recorded — *done when* tested.
- [x] 10.2 Team tasks from the ownership map with due times from severity, reminders and escalation; support reply draft — *done when* a test shows an overdue task escalates.
- [x] 10.3 Postmortem markdown from the audit log, every statement linked to evidence — *done when* tested.
- [x] 10.4 MCP server exposing get_risk, get_root_cause_ranking, get_incident_brief, list_open_tasks — *done when* an MCP client session lists and calls the tools.
- [x] 10.5 Live check — *done when* one chaos run produces notices, tasks with due times, an escalation and a postmortem.

## Phase 11 — RefundGuard (build plan "Phase 6")
- [x] 11.1 Signals (video metadata/C2PA/hash/detector/live-capture, behaviour, order facts); missing = unknown — *done when* unit-tested.
- [x] 11.2 Explainable scoring (logistic regression + hard rules) with decisions approve / ask for live recording / human review; no reject path — *done when* a test proves no input can produce a rejection.
- [x] 11.3 Synthetic claims dataset + evaluation (precision, recall, false-accusation rate; video-only vs all signals) — *done when* one command writes the report to `results/refundguard/`.
- [x] 11.4 Review queue in the web UI — *done when* it renders claims with score, decision and reasons.

## Phase 12 — Evaluation harness + control-room UI (build plan "Phase 7")
- [x] 12.1 `make eval`: lead-time buckets, root-cause top-1/top-3, agent metrics, RefundGuard → markdown + JSON — *done when* it runs end to end from a clean state.
- [x] 12.2 UI: incidents (briefs, tasks, approvals), refund queue, results page from the eval report — *done when* each renders with real data.
- [x] 12.3 Docs: README, RESULTS, INTERVIEW_NOTES, DECISIONS updated with measured numbers only — *done when* every number traces to `results/`.

## Phase 13 — Production deployment preparation
- [x] 13.1 Private production values file is ignored; chart rejects unresolved production placeholders and retains `agent.rbac.allowActions: false`.
- [x] 13.2 Document Secret names, keys, formats, secure provisioning, build/tag/push, deployment, and smoke-test commands.
- [x] 13.3 CI validates production Helm rendering, runs tests, builds both images, and scans images/secrets.
- [x] 13.3a Readiness gate usable from Windows PowerShell (no WSL), Secret helper hardened and tested offline, chart prod guards + values schema, CI checks runnable locally — *done when* the local checks above pass (2026-12-21).
- [ ] 13.4 Validate production values and provision credentials — blocked on the owner's Kafka, database, OIDC, TLS, and registry choices.
- [ ] 13.5 Push approved release images, install into verified production cluster, and pass smoke tests — blocked on production registry and cluster access.

## Phase 14 — Vercel deployment of the front end
- [x] 14.1 Vercel build writes a validated `dist/config.json` (https-only `VITE_API_URL` / `VITE_AGENT_URL`) — *done when* no page load logs a 404 and `npm test` covers the validation.
- [x] 14.2 Opening reel built from tracked sources (`web/opening/src`) with compiled Tailwind, vendored three.js and self-hosted fonts, served at `/opening/` — *done when* it loads under the unchanged CSP with 0 violations and 0 third-party requests.
- [x] 14.3 Opening backend bridge uses the real `/healthz` and labels the other endpoints as proposed; sends nothing without a configured API — *done when* the browser suites pass hosted and standalone.
- [x] 14.4 Root `vercel.json` + `.vercelignore` files and `npm run check:vercel` in CI — *done when* both configs agree and CI runs the exact Vercel build.
- [ ] 14.5 Deploy to a real Vercel project and check the live headers — blocked: needs the owner's Vercel account.
- [x] 14.6 Standalone `frontend/` at the repo root (split build of the opening page: index.html, css/, js/, fonts/), generated from `web/opening/src` — *done when* CI rebuilds it with no diff and the browser suites pass on it.
- [x] 14.7 Console view 06 · Live TraceGuard reads the real API (`/predict`, `/history`, `/health`) and agent (`/incidents`, `/approvals`, `/tasks`) with timeouts, retries, a circuit breaker and operator actions — *done when* the mocked live suite passes on all builds and the view shows real data from the running services.
- [x] 14.8 Root `vercel.json` in Vercel services mode: one public service `web` at `/`, no bindings (browser-only frontends; backends stay on Kubernetes) — *done when* it validates against Vercel's schema and `check:vercel` passes, failing on broken variants.
