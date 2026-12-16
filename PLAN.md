# TraceGuard — Plan

## STATUS
- **Current phase:** 2.4 full collection RUNNING (restart #3), plus non-blocking work (Vercel dashboard, docs)
- **Full collection:** restarted 2026-12-16 ≈09:00, **expected finish ≈17:05** (8 h + wind-down).
  Log: `logs/full-collection.log`; data: `data/full/`. The run at 06:05 was lost to Modern Standby
  (the display timed out → standby, 960/1023 empty windows); see DECISIONS. Now `keep_awake` also holds
  the display on, and `scripts/keep_awake.py` runs alongside (log `logs/keep-awake.log`).
- **Last completed:** 7.1–7.3 web dashboard (builds; every tab rendered and checked in headless Edge with
  the short-run export).
- **Phase 7 done:** live mode verified against the local API (Kafka → windows → model → `/predict`, `/health`, `/metrics`; CORS OK) using a temporary short-run bundle that is not committed or reported. `scripts/export_bundle.py` (best seed by **val** PR-AUC) is ready for the full run.
- **After the full run finishes:** `make dataset report RUN=full` → `make train RUN=full` (3 seeds) →
  `make results RUN=full` → export serving bundle → rebuild API image → `make demo` → re-export the
  dashboard data (`--run full`) → fill RESULTS.md/README.
- **Blockers:** none. **Owner: please keep the lid open and the laptop plugged in until ≈17:05**
  (closing the lid suspends the machine; suspends are now masked out of the dataset but lose data).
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
- [ ] 2.4 FULL collection run in the background (log to `logs/`) — *done when* ≥6 h of windows exist and include every fault type.

## Phase 3 — Dataset
- [x] 3.1 Feature tensor `[time, service, feature]` + call-graph adjacency from spans — *done when* shapes are checked by a unit test.
- [x] 3.2 Labels: failure = frontend SLO breach (thresholds from normal data); target = breach within horizon H and not already breaching — *done when* unit tests cover the label edge cases.
- [x] 3.3 Time-based train/val/test splits with gaps + held-out unseen-fault-type test set — *done when* a test asserts no overlap or leakage and the gaps hold.
- [x] 3.4 Dataset report (`results/dataset_report.md` + plots) — *done when* the report shows counts, class balance, fault breakdown, example timelines.

## Phase 4 — Models
- [x] 4.1 Evaluation module: PR-AUC, ROC-AUC, F1@threshold chosen on val, false alarms/hour, lead time per fault episode — *done when* unit-tested on toy inputs.
- [ ] 4.2 Baselines: static thresholds, Isolation Forest — *done when* results JSON exists for val/test/unseen.
- [ ] 4.3 LSTM and GRU — *done when* trained (short then full) with results JSON.
- [ ] 4.4 Call-graph Transformer: masked-reconstruction pre-training → fine-tuning — *done when* results JSON exists.
- [ ] 4.5 Ablations: no pre-training, no call-graph attention (full attention) — *done when* results JSON exists.
- [ ] 4.6 Results table + plots (`results/`, `docs/figures/`) from one script — *done when* `make results` regenerates the table from JSON.

- [ ] 4.7 Extra metrics: time-to-failure error (TTF regression head vs a naive baseline), root-cause ("downstream risk") accuracy of the suspected service vs the fault-log target, per-model inference latency and training time — *done when* they appear in the results JSON and table.

## Phase 5 — Serving + demo
- [ ] 5.1 FastAPI service: Kafka consumer thread → rolling windows → model; `/health`, `/predict`, `/metrics` — *done when* tests pass and the live container answers all 3 endpoints.
- [ ] 5.2 Inference latency measured — *done when* p50/p95 latency is written to `results/latency.json`.
- [ ] 5.3 Grafana dashboard (failure probability, alert threshold, frontend p95 / error rate, suggested mitigation) — *done when* provisioned automatically and shows live data.
- [ ] 5.4 `make up` from a clean clone; `make demo` injects a fault and the alert fires before the SLO breach — *done when* a real demo run logs alert time < breach time.

## Phase 6 — Quality + docs
- [x] 6.1 Unit tests for collect/data/models/serve; ruff clean — *done when* `make test` and `make lint` pass.
- [ ] 6.2 GitHub Actions CI (lint + tests on CPU, no cluster) — *done when* the workflow passes locally via the same commands (and on GitHub if a remote exists).
- [ ] 6.3 README.md (problem, Mermaid diagram, quickstart, results, limitations, future work) — *done when* written with numbers taken from `results/`.
- [ ] 6.4 RESULTS.md (real numbers, plots, honest analysis, 4 resume bullets) — *done when* every number traces back to a results file.
- [ ] 6.5 docs/INTERVIEW_NOTES.md (every design choice explained simply) — *done when* it covers every component and each concept named in the code.
- [ ] 6.6 Final secret scan + clean-clone check — *done when* no secrets are found and `make up` works from a fresh clone.

## Phase 7 — Vercel dashboard (web/)
- [x] 7.1 Vite + React + TS app with pinned deps (package-lock) and vercel.json — *done when* `npm run build` succeeds.
- [x] 7.2 Export script `scripts/export_dashboard_data.py` → `web/public/data/*.json` from real results/runs (labelled "recorded") — *done when* the JSON is generated from results files only.
- [x] 7.3 Pages: overview + architecture, per-service risk, fault timeline vs alerts, model comparison, interview notes — *done when* each renders with recorded data in a browser.
- [x] 7.4 Live mode: `VITE_API_URL` → polls `/predict` + `/health` (CORS enabled on the API) — *done when* it shows live predictions from the local API.
- [x] 7.5 Deploy docs (README section) — *done when* the steps to deploy on Vercel are written and the build output is verified locally.
