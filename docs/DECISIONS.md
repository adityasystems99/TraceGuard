# Decisions log

Each entry: date, decision, reason, alternatives considered.

## 2026-12-15 — Brief reconstructed
The brief file `TraceGuard-Prompt.txt` was empty (0 bytes). The owner said to continue, so
docs/BRIEF.md is rebuilt from the kickoff instructions and is clearly marked as rebuilt.

## 2026-12-15 — Tooling without admin rights
The account is not admin and winget is missing. helm 3.16.4 came from get.helm.sh, and GNU
make 4.4.1 came from the MSYS2 package (it runs inside Git Bash). Both are installed in `~/bin`.

## 2026-12-15 — Python 3.12 for the project
The system Python is 3.14. ML wheels (torch, confluent-kafka) are most reliable on 3.12, so the
project venv is built with `uv venv --python 3.12`.

## 2026-12-15 — Split: kind for the app, Docker Compose for the data plane
Online Boutique, the OTel Collector and fault injection run in kind (realistic Kubernetes).
Kafka, Jaeger, Prometheus, Grafana and the inference API run in Docker Compose on the same
Docker network as kind (`kind`). That keeps the cluster small (16 GB Docker limit) and makes the
data plane easy to restart without touching the app.

## 2026-12-15 — CPU-only, small models
There is no NVIDIA GPU (AMD Radeon 780M iGPU), so all training runs on the CPU. The models stay
small (well under 1M parameters) and the dataset uses 10 s windows.

## 2026-12-15 — Fault ramps tuned from a real test (all 5 types, productcatalogservice)
Measured frontend p95 (normal ≈160 ms): net-delay 25 ms already gave 381 ms and 50 ms gave
594 ms, which leaves too little precursor, so the delay ramp now starts at 5 ms
(5→320 ms, 40 s stages). cpu-stress only reached about 1.3× p95 until its last stage, so its
stages are stronger now (up to 8 workers). net-loss ramps smoothly (256 ms → 15 s, then
errors). mem-stress OOM-kills the pod at 128 MB: an abrupt failure with no trace precursor.
It is kept as a hard held-out case. pod-failure gives about 87% errors at once.
Faults on productcatalogservice under heavy delay also trigger liveness-probe restarts, a
realistic cascade.

## 2026-12-15 — Port 8080 unavailable
Windows refused to bind host port 8080, so the shop is exposed on localhost:18080.

## 2026-12-15 — Trace coverage: 7 of 10 app services emit their own spans (8 after the adservice fix)
Checked against the Online Boutique v0.10.7 source:

| service | language | own spans? | why |
|---|---|---|---|
| frontend, checkout, productcatalog | Go | yes | OTel SDK in code (ENABLE_TRACING=1) |
| currency, payment | Node.js | yes | OTel SDK in code |
| email, recommendation | Python | yes | OTel SDK in code |
| shippingservice | Go | **no** | `initTracing()` is a `// TODO Implement OpenTelemetry tracing` stub |
| adservice | Java | **no** | `initTracing()` is a TODO stub |
| cartservice | C# (.NET 10) | **no** | no tracing code at all |
| loadgenerator, redis-cart | Python/Redis | no | traffic generator / datastore (not app services) |

This is not caused by sampling or the collector config: the collector receives everything that
is sent (no sampler is configured).

**Fixes considered:**
- adservice: **fixed (owner approved, 2026-12-15).** The OpenTelemetry Java agent v2.33.1 is
  downloaded by an init container and attached with `JAVA_TOOL_OPTIONS`, exporting OTLP/HTTP
  to the collector. It needs no code change. Verified: adservice appears in Jaeger and its
  server spans are in Kafka. The agent slows JVM start-up past the original 20 s liveness delay
  (one probe kill was observed), so adservice got a startup probe (up to 3 min). Memory limit
  raised 300→512 Mi for the agent. The init container needs internet access to GitHub at
  pod start.
- cartservice: built as a trimmed, self-contained single file with `DOTNET_EnableDiagnostics=0`,
  so .NET auto-instrumentation (CLR profiler + startup hooks) cannot attach. It would need a
  rebuilt image, so this is out of scope.
- shippingservice: Go has no runtime agent. It would need a code change or a privileged eBPF
  sidecar, so this is out of scope.

**Mitigation in the model:** all three stay as graph nodes. Their features come from the
callers' CLIENT spans (the `in_*` features: call count, error rate, p50/p95 as seen by the
caller, network included), and the callee is parsed from the gRPC method name. In the fault
test, cart/shipping were seen through callers in 100% of windows and adservice in 75%.

## 2026-12-15 — Failure label uses frontend p99 (owner's requirement)
Failure onset = frontend p99 > SLO, or frontend error rate > 5%, sustained for 2 or more
windows (20 s). The p99 SLO is fitted on fault-free training windows: max(3 × median p99,
1.5 × the 99.9th percentile of p99), rounded up to 50 ms. In the fault test, normal p99 had a
median of 198 ms and a max of 290 ms, which gives a 600 ms SLO.
One rule was added beyond p99/errors: **traffic collapse** (frontend requests < 40% of the
normal median). If the frontend itself is down, it emits no spans, so p99 and error rate would
wrongly look healthy.

## 2026-12-15 — Fault signal check (frontend p99 / error rate; target productcatalogservice)
Normal baseline: frontend p99 median ≈200–220 ms. "Onset" = first window of a ≥20 s breach of
p99 > SLO (600–700 ms on these small normal samples), error rate > 5%, or a traffic collapse.

| fault | p99 during (median / max) | max error | onset after fault start | verdict |
|---|---|---|---|---|
| net-delay, old ramp 25→800 ms | 792 / 5425 ms | 89% | 44 s | STRONG, too abrupt |
| **net-delay, new ramp 5→320 ms** | 656 / 4678 ms | 0% | **161 s** | STRONG, gradual |
| cpu-stress, old stages | 292 / 595 ms | 0% | none | **WEAK** |
| **cpu-stress, new stages (to 8 workers)** | 499 / 930 ms | 1% | **207 s** | STRONG, gradual |
| pod-failure | 23 / 59 ms (error pages) | 90% | 7 s | STRONG, abrupt |
| net-loss (unseen) | 2514 / 31087 ms | 84% | 79 s | STRONG, gradual |
| mem-stress (unseen) | 160 / 659 ms | 91% | 150 s | STRONG, abrupt (OOM kill) |

Every onset comes after its fault starts. The precursor actually available (fault start to
onset, with latency climbing in the stages before the breach) is about 80–200 s for the ramping
faults, enough for the 60 s horizon. It is about 0 s for pod-failure, and for mem-stress, whose
latency does not rise before the OOM kill. Early warning is not expected for those two.

## 2026-12-15 — Bug found and fixed: .gitignore hid two packages
The patterns `data/` and `models/` matched at any depth, so `traceguard/data/` and
`traceguard/models/` were never committed, and ruff skipped them because it honours
.gitignore. The patterns are now anchored (`/data/`, `/models/`, `/logs/`). Separately, Python's
Windows default encoding (cp1252) crashed when writing "→"/"±". All text file I/O now passes
`encoding="utf-8"`.

## 2026-12-15 — Bug: consumer group reuse replayed old spans (fixed before the full run)
The consumer's Kafka group id came from the output folder name (`windows`), so the short-run
mem-stress top-up joined the same group as the short run and resumed from its old offset.
Windows were closed on wall-clock time while the backlog was still being read, which produced
incomplete windows and 11,393 late-dropped spans. Fixes: (1) a fresh group id per consumer
process (collector and API), always starting at the live end of the topic; (2) windows close on
*span* time while the consumer is catching up and on wall-clock time only once it is caught up,
so real outages still produce empty windows. The affected replay range of the short run
(window_start 1797350960–1797351520, before the mem-stress fault started) was deleted from
`data/short`. The full run uses the fixed code.

## 2026-12-16 — First full run lost to laptop sleep; orchestrator made suspend-proof
The 8 h run started at 22:00 slept through the night (Windows idle sleep). On waking the
orchestrator saw 8 h of wall time gone and stopped with 0 episodes. Fix: the orchestrator calls
`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` to block idle sleep (no admin
needed), and a suspend-aware clock detects time jumps, logs them, and leaves them out of the run
time (recorded in meta.json as `suspends`). Restarted at 06:05 on 2026-12-16. Closing the lid
still suspends; the windows lost during a suspend are simply missing (marked not present).

## 2026-12-16 — Second full run also lost to sleep: Modern Standby needs the display flag
The 06:05 run suspended twice (1 h and 1.6 h) during its first episode. This laptop supports only
Modern Standby (S0 low-power idle, checked with `powercfg /a`), which goes to standby when the
display times out, and `ES_SYSTEM_REQUIRED` alone does not stop that. The cluster sleeps too, so
960 of 1023 windows were empty and would have looked like a traffic collapse. Decisions:
(1) `keep_awake()` now also sets `ES_DISPLAY_REQUIRED`, and `scripts/keep_awake.py` can hold the
machine awake for any long job; (2) the dataset builder masks every recorded suspend (plus 60 s to
settle) as missing data (`mask_suspends`, unit-tested), so a suspend can never create fake
incidents; (3) the run was discarded (kept as `data/full-failed-sleep2/`, not used) and restarted
at ≈09:00. Closing the lid still sleeps the machine; that needs the owner.

## 2026-12-16 — Web dashboard: static site + recorded-run JSON, live mode optional
Vercel hosts static sites well but can't reach a laptop's Kafka. So the dashboard is a static Vite
+ React app that reads JSON exported by `scripts/export_dashboard_data.py` from real result files
(each file carries `provenance: {kind: "recorded", run, source, exported_at}`, shown as a badge;
a `short` run is flagged as a smoke test). Live mode is opt-in: it polls the API's `/predict` and
`/health` from `VITE_API_URL` or a URL typed into the page. No numbers are typed into the frontend.

## 2026-12-16 — Split fractions 0.55/0.15/0.30 → 0.50/0.20/0.30 (before any training)
With the default split, the full run's validation period (55–70% of the run) happened to contain
only 2 SLO incidents (6 positive samples), too few to pick an alert threshold or early-stop on.
Checked using **label counts only** (no model had been trained on the full run): 0.50/0.20/0.30
gives train 21 / val 5 / test 14 incidents. The test period is unchanged (still the last 30%, where
the unseen fault types live), so this cannot tune anything toward the test set.

## 2026-12-16 — Training protocol v2: cross-validated epochs/thresholds, cleaner labels
**Problem found in v1** (`results/full-v1/`, kept for comparison): every neural model's
validation PR-AUC peaked at epoch 0, so early stopping (patience 8) restored the epoch-0
weights: they were effectively trained for one epoch. The validation split held only 4 incidents
(2 pod-failure, 2 cpu-stress) unlike training (mostly net-delay), so it was a noisy yardstick.
A synthetic sanity test also showed batch 64 / lr 1e-3 learned an easy rule far too slowly
(PR-AUC 0.20 after 15 epochs vs 0.94 for batch 32 / lr 3e-3).

**v2 (chosen without looking at any test result):**
- Forward-chaining CV over train+val (5 contiguous blocks, edges placed so each block has about
  the same number of positive windows; fold k trains on blocks < k minus a lookback+horizon gap,
  validates on block k, k = 2..4). Each fold has ≈25 positives instead of one 16-positive split.
- Neural models: epochs = argmax of the smoothed mean fold PR-AUC curve (max 40); the final model
  is retrained on all of train+val for that many epochs. Every model's threshold = max F1 on
  the out-of-fold windows, then frozen. Pre-training uses the train+val windows (no labels).
- "Signal-free" positives are dropped from the training loss: windows labelled positive only
  because a fault that starts *after* the window will break the SLO (e.g. most pod-failure
  lead-up). Evaluation labels are unchanged, so these still count against every model.
- Fine-tuning: batch 32, lr 3e-3, AdamW weight decay 1e-3, Gaussian feature noise (σ 0.05) and
  10% (time, service) token dropout as augmentation.
- New tests: forward-only folds, positive-balanced folds, signal-free labelling, epoch choice,
  a learnability sanity check, and an end-to-end integration test (collector-format windows →
  dataset → CV training → bundle → live Predictor → FastAPI) asserting the live probability for a
  window equals the offline score (no train/serve skew).

## 2026-12-17 — Serving bundle committed; alert display relative to the threshold
- `deploy/model/bundle.pt` (141 KiB: weights, scaler, call graph, threshold) is committed so a
  clean clone can `make up` without training first. It contains no data and no secrets.
  `models/` (all checkpoints) stays ignored. It is the Transformer seed with the best
  *cross-validation* AUPRC (seed 2), not the best test seed, so test data never picked it.
- The cross-validated threshold of that seed is 0.0057: the model's raw probabilities are
  small except near failures. Grafana's stat panel now shows risk as a multiple of the alert
  threshold (orange at 0.5×, red at 1×), the probability chart uses a log scale, and the web
  live view prints 2 significant digits. This keeps the colours correct after any retrain.
- `make demo` used to report "first alert" counting a window that ended before the fault was
  applied, and a one-window flicker. The summary now counts only windows that end after the
  fault starts and reports three leads: first alert, sustained alert (on without a gap until
  the breach) and confident alert (p ≥ 0.5). RESULTS.md quotes the sustained and confident ones.
- (later the same night) A demo from a fresh clone showed "no early warning" because a single
  10 s p99 blip, 5 s after the fault started, counted as the breach. The demo now uses the
  dataset's incident definition (≥ 2 consecutive breaching windows) and still reports the first
  single breaching window. All three demo summaries were recomputed from their unchanged
  timelines, and RESULTS.md shows both definitions, including that run 3 has no warning
  under the single-window one.

## 2026-12-17 — Owner's extended build plan: extend, don't rebuild
The owner pasted a 7-phase plan that describes a different stack (a custom "ShopLite" shop
with Postgres, Redpanda, Tempo, Loki, Slack). Asked and answered (owner's choices):
- **Extend the finished system** instead of rebuilding. Online Boutique, the 8 h dataset, the
  trained Transformer and RESULTS.md stay; the plan's Phase 1 (ShopLite: saga, outbox, payment
  idempotency) is not built, and Phase 2 is covered by the existing collection (Loki logs, DB
  connection exhaustion and bad-deploy faults are not covered).
- **No LLM API key for now**: LLM code is written against the official Anthropic SDK and tested
  with a mocked LLM; live runs use a deterministic planner that is clearly labelled.
- **No Slack**: approvals and briefs go to the web UI and a local log; a Slack adapter
  interface exists for later.
- **CLAUDE.md merged**, not replaced: the honesty rules and hardware notes stay.
State for the new parts lives in SQLite (`data/traceguard.db`, ignored) instead of Postgres:
one file, no extra container in Docker's 16 GB, and enough for one laptop.

## 2026-12-17 — Phase 8: alert policy, Kafka outputs, fallback, universal lock
- Alerts: hysteresis (open ≥ 1× threshold, clear < 0.5×) + 3-window hold-down + one id per
  incident. Topics `traceguard.risk` (every window) and `traceguard.alerts` (opened/closed,
  keyed by incident id so consumers can de-duplicate).
- Publishing is best-effort (idempotent producer + circuit breaker): a Kafka outage must never
  stop predictions; dropped messages are counted in /metrics.
- Fallback = the static SLO-proximity rule (threshold 0.8 × SLO via env), used when the bundle
  fails to load or inference throws; outputs are marked `mode=fallback` and carry no
  probability (the rule's score is not one).
- After a laptop suspend the API replays the span backlog quickly, so the agent must ignore
  alerts whose window is old (see phase 9).
- `requirements.lock` is now compiled with `--universal`: adding `mcp` pulled in `pywin32`,
  which would have broken the Linux image and CI without a platform marker. Versions unchanged.
- Live check: in a `make demo` run the incident opened ~70 s before the SLO incident window,
  but the top suspect was recommendationservice (a caller of the injected
  productcatalogservice, which ranked 2nd). Root-cause ranking is revisited in phase 9/12 with
  rule selection on dev-period incidents only.

## 2026-12-17 — Phase 9: incident agent
- **Root-cause rule chosen on dev incidents only.** `scripts/eval_rootcause_rules.py` ranks
  services on the window before each fault-caused SLO incident and compares with the fault
  log (`results/full/rootcause_rules.json`). Dev period (train+val, 24 incidents): z-score
  top-1 0.125 / top-3 0.417; a z-score + "abnormal callee" variant was identical; the
  call-path rule reached top-1 0.375 / top-3 0.542, so call-path was chosen. Reported, not used
  for the choice: test (4 incidents) top-1 0.25 → 0.50, unseen fault types (9 incidents)
  0.111 → 0.111, i.e. **no gain on unseen faults**, and 4 test incidents are too few to show
  anything on their own. Chance top-1 is 0.1.
  How it got there: the test numbers of the first two rules were printed once before the
  call-path rule was written; the rule was designed from dev-incident diagnostics only
  (net-delay made callers look slow while the callee's own spans did not; a slow caller's
  callees all looked slow from its side). Its first version had an operator-precedence bug that
  put the frontend second in the ranking (dev 0.375 / 0.583, and its test/unseen numbers were
  seen). The unit test caught it; the fixed rule is the one described in its docstring, and a
  "walk top-down from the frontend" start was compared on dev only and tied, so the simpler
  start was kept. The bug's extra top-3 hit came from putting the frontend in every top 3.
  The live API and the agent use call-path in model mode (it needs the call graph from the
  bundle); fallback mode keeps z-score. RESULTS.md's "downstream risk accuracy" is still the
  z-score rule at the model's first alert, as recorded.
- **Manual agent loop** on the Messages API (not the SDK tool runner): every tool call has to
  be audited, checked against hard limits, and gated by approval for actions, which needs
  control over each turn. `submit_brief` is a strict tool and the result is re-validated with
  Pydantic (one retry with the errors, then the deterministic planner). Forced `tool_choice`
  is not allowed on the default model, so the prompt asks for `submit_brief` and a missing
  brief gets one nudge. LLM calls send `fallbacks="default"` (server-side refusal fallback).
- **Deterministic planner confidence** is the ranking rule's dev top-1 accuracy (0.375 for
  call-path), a base rate and labelled as such, replacing an ad-hoc margin formula.
- **The agent runs on the host** (`make agent`), not in compose: its tools need kubectl and the
  kind kubeconfig, which should not be mounted into a container. It binds to 127.0.0.1 and
  only allows the local UI origin, because approving runs kubectl.
- **Not built from the plan's tool list:** `toggle_feature_flag` and `replay_dead_letter`
  (Online Boutique has no feature flags or dead-letter queue); logs come from `kubectl logs`
  (no Loki); "deploys/config changes" come from ReplicaSets and ConfigMap timestamps. The Slack
  adapter is only an interface (`post_brief`); briefs go to the notifications table and the log.

## 2026-12-17 — Phase 11: RefundGuard
- **Synthetic data only.** There is no real claims data; `traceguard/refundguard/data.py`
  writes its assumptions out (10% fraud; re-used video 25%, AI/edited video 30%, serial
  claimer 25%, "clean" fraud that looks honest 20%; honest false positives; heavy
  missingness). The report (`results/refundguard/report.md`) says this in its first line.
- **No reject path.** Decisions are `approve`, `request_live_recording`, `human_review` (a
  `Literal`); hard rules can only raise the outcome. A 3000-claim fuzz test reaches all three
  outcomes and nothing else.
- **Missing = unknown, enforced as a policy.** The first version filled unknown signals with 0
  (mid-scale) and added "known" flags. On a short run, honest claims with no detector score were
  flagged about twice as often as those with one: a typical honest claim is *cleared* by a low
  detector score, so a claim without one stays near the base rate. That is statistically
  sensible but breaks the owner's rule, so unknown signals are now scored as the median honest
  value and there is no "known" feature. Full run (all signals, test): honest friction 0.011
  when the detector score is unknown vs 0.106 when known, 0.079 vs 0.111 for C2PA. The cost is
  lower recall for fraud whose signals are missing.
- **Thresholds** were set on validation for at most 10% of honest claims being asked for
  anything and at most 2% going to a person. On test (all signals), 3.6% of honest claims went
  to a person: 2.1 points of that come from hard rules (re-used video, no delivery scan, a
  live recording that still looks synthetic), which the cap does not cover. Video signals
  only vs all signals: AUROC 0.779 vs 0.902, flagged recall 0.578 vs 0.807, fraud approved
  0.422 vs 0.193.

## 2026-12-17 — Phases 9-10 live checks, workflows and MCP
- **Two live `make demo` runs** (net-delay on productcatalogservice), agent on the host with
  the deterministic planner:
  - Run 1 (`results/live/phase9_agent_incident.json`, demo `results/demo/20261217-134243.json`):
    alert sustained 110 s before the SLO incident (confident 70 s). The brief named
    **productcatalogservice**, the injected service, with evidence ids; nothing was removed by
    the verifier.
  - Run 2 (`results/live/phase10_incident.json`, demo `results/demo/20261217-135611.json`):
    alert sustained 100 s before (confident 60 s). The brief named **recommendationservice**,
    a caller of the injected service: **a miss**. productcatalogservice was 2nd with robust z
    1.95, just under the call-path rule's 2.0 chain threshold. The threshold was not changed
    after seeing this (one live run is not a basis for tuning).
  The first run's brief also showed wording problems that were fixed before the second run:
  server-side p95 of a network-delayed service printed as "0 ms" (now both server-side and
  caller-side p95 with min/last/max, from a new `traceguard_service_caller_p95_ms` gauge), an
  OpenTelemetry export span reported as the "slowest span" (the trace tool now drops
  health-check/export spans like the aggregator does, and reports the suspect's own slowest
  span), the suspect missing from the blast radius, and lifetime pod restarts from the day
  before (now only a restart within the last hour is claimed).
- **Workflows** (`traceguard/agent/workflows.py`) run as hooks of the agent service: notices
  per customer segment (template; an LLM writer is optional and validated, with the template
  as fallback), rate-limited per segment; tasks from `deploy/ownership.yaml` with due times by
  severity, reminders at half-time and one escalation when overdue; a support reply draft; a
  postmortem from the audit log on incident close. Run 2 produced 2 notices, 3 tasks, 3
  reminders, 3 escalations (due times shortened to 3 min via `TG_TASK_DUE_S` for the demo)
  and `results/live/phase10_postmortem.md`. Nothing is delivered by email/SMS/Slack.
- **MCP server** (`python -m traceguard.mcp_server`, mcp 2.3.0 `MCPServer`, stdio) exposes five
  read-only tools; tests list and call them in-process and over a real stdio session.
- **Replay fixture**: `tests/fixtures/agent_replay*.json` is run 2's recorded backend
  responses, cut down by `traceguard.agent.replay.sanitize` to the fields the tools read.

## 2026-12-17 — Phase 12: one evaluation report (`make eval`)
- **What it reads.** `traceguard/eval_report.py` builds `results/eval/report.json` and
  `report.md` from files the pipeline already wrote:
  - `results/full/summary.json`;
  - the saved scores in `data/full/scores`;
  - `results/demo`, `results/live` and `results/refundguard`.
  It invents nothing and tunes nothing.
- **Per-incident leads.** These were not stored, only their median and mean. So
  `evaluation.incident_leads` was factored out of `event_metrics` (same logic; the existing
  tests pass) and the report recomputes the leads. For every model, seed and split, it asserts
  that the warned count equals the recorded `incidents_warned`. All 28 combinations passed (6 models; the two rules have one seed).
- **Root-cause rule comparison.** It moved from the script into `traceguard/rootcause_eval.py`,
  so the script and the report share one implementation. The script's output after the move
  was byte-identical to the committed `results/full/rootcause_rules.json`.
- **Fresh clone without `data/`.** Early-warning buckets are marked skipped. Root-cause numbers
  are read from the committed rule file and labelled as read, not recomputed. Live demos, agent
  metrics and RefundGuard need no `data/`. Checked in a fresh clone: exit 0.
- **Agent metrics.** They count what the verifier checks: summary, root-cause claims, actions
  and the customer estimate. Timing is taken from the audit log. Only the deterministic planner
  ran live; the report says so and shows no LLM numbers.
- **RefundGuard** is rerun by the report. The run is deterministic (seeded) and reproduced the
  committed `results/refundguard/` files exactly.
- **UI.** The exporter copies the report to `web/public/data/eval.json`, and a new "Results"
  tab renders it. The tab was checked with a headless-browser screenshot.

## 2026-12-17 — Control-room opening page (web only)
- **No backend change.** The API has no history endpoint, so in Live mode the timeline and the
  alert list cover only the windows seen since the page connected (up to 360). A `/history`
  endpoint would fix that; it is not built, and the page says what it covers.
- **SLO limits shown on the tiles** come from the recorded dataset's config
  (`timeline.json` → `slo`) and are labelled that way; the live API does not publish them.
- **"Preceded the breach"** uses the dataset's incident definition (2+ consecutive breaching
  windows) within the alert's 60 s horizon; single breaching windows are reported separately.
- **Colours.** The dark theme is scoped to the control room. Blue series on the dark surface
  passed the palette validator; blue + violet for injected faults failed it, so faults use a
  neutral hatched texture with a text label instead of a second hue.

## 2026-12-19 — Published ports bound to loopback
- **Why.** Compose published Kafka (no auth), Grafana (default admin account), Prometheus,
  Jaeger and the API on all interfaces, so they were reachable from other machines on the same
  network (e.g. campus Wi-Fi). Every published port is now `127.0.0.1:P:P` plus `[::1]:P:P`.
  Containers and kind pods are unaffected: they use the `kind` Docker network by name.
- **Why both address families.** `localhost` resolves to `::1` first on this machine, and Windows
  waits before reporting a refused loopback connection. With an IPv4-only binding, every
  Python client dialling `localhost` would pay that wait before falling back to IPv4. A
  throwaway container bound to both answered on `::1` and `127.0.0.1` and refused the LAN
  addresses.
- **Correction (same day): the API must listen on both families.** The kind network has IPv6,
  so Docker forwards `[::1]` to the container's IPv6 address. uvicorn's `--host 0.0.0.0` is
  IPv4 only, so `localhost:8000` connected and then got an empty reply (the first version of
  this change, already pushed, had this bug; `make up`'s health wait only passed by luck).
  `--host ::` is IPv6-only (asyncio marks IPv6 server sockets V6ONLY). Compose now runs the
  API with `--host ""`, which opens one socket per family. Checked at the HTTP level: the API,
  Grafana, Prometheus and Jaeger answer on `localhost`, `[::1]` and `127.0.0.1`. A Kafka
  client lists the topics via `localhost:29092`. All five ports are refused on every LAN
  address.
- **kind shop port (18080): IPv4 loopback only.** The kind cluster is IPv4-only. A `[::1]`
  mapping was tried on a throwaway cluster: it accepted connections and dropped them, so
  `localhost` failed outright instead of falling back to IPv4. The config therefore sets
  `listenAddress: 127.0.0.1` only (tested on a throwaway cluster: 127.0.0.1 and `localhost`
  answer, the LAN address is refused). kind fixes port mappings at creation, so the running
  cluster keeps its old all-interfaces binding until `make down && make up`.
- **Tunnels still work.** A tunnel such as `cloudflared tunnel --url http://localhost:8000`
  runs on the host and connects over loopback. Only tunnel the read-only API, never the agent
  (8001), Kafka or Grafana.

## 2026-12-21 — Local kind deployment of the production chart
- **Target:** the project's own `kind-traceguard` cluster (loopback API server, node
  `traceguard-control-plane`), release `traceguard` in namespace `traceguard`. The other kind
  context (`private-relay`) belongs to a different project and was not touched.
  `scripts/local-deploy.sh` refuses any other cluster.
- **Dev dependencies instead of production ones:** plaintext single-node Kafka and PostgreSQL in
  `traceguard-deps` (`deploy/local/deps.yaml`), Postgres password generated at deploy time. The chart
  runs as `environment: staging`, so OIDC, the required model and PostgreSQL stay mandatory.
- **OIDC without an identity provider:** a static JWKS Secret (the chart's own `auth.oidc.jwksFile`
  option) with a locally generated RSA key in the Git-ignored `.local/`. Tokens are verified by the
  production code path (signature, exp, issuer, audience, roles). Negative cases tested: wrong
  audience, expired, garbage.
- **No ingress/TLS locally:** kind has no ingress controller and its port mappings are fixed at
  creation, so access is by port-forward. Ingress/TLS are covered only by render checks.
- **Topics pre-created, local agent replays from `earliest`:** the first run lost the first alert
  because the agent subscribed before the topic existed (`auto.offset.reset=latest`). Production
  topics must exist beforehand; locally this is a Job plus `TG_AGENT_OFFSET_RESET=earliest`.
  The chart default stays `latest`.
- **Chart fixes:** numeric env values via `int64` (Helm rendered `1e+06`); web gateway config
  mounted over the image's nginx template. Regression checks added to CI.
- **Review fixes (independent adversarial review, 15 confirmed findings):** numeric env values go
  through a `traceguard.num` helper (integral -> integer, fraction kept, non-number fails the
  render; a bare `int64` silently turned "2.5" or "abc" into 0); prod refuses `localDevelopment: true`
  and `pullPolicy: Never`; Kafka writes to its volume (`KAFKA_LOG_DIRS`); `local-deploy.sh` reads the
  dev DB password back from its Secret and rolls pods when a `:local` image changes;
  `prod-readiness.sh` checks the rendered RBAC and the Secret names from the values file.
- **Production:** still BLOCKED (no cluster, registry, Kafka, PostgreSQL, OIDC, domain, TLS).
  Nothing was pushed or deployed outside the local cluster.

## 2026-12-21 — kubectl removed from the backend image
- **Why:** every pinned kubectl release (v1.33.13, v1.34.13, v1.35.12) carried unfixed HIGH
  vulnerabilities (Go stdlib, x/net, x/text), so the CI image gate could not pass. Removing the
  binary cleared the backend scan (28 findings -> exit 0) without weakening any threshold.
- **Cost, stated plainly:** the agent's `search_logs`, `list_recent_deploys`,
  `list_config_changes`, `k8s_describe` and approved scale/rollback actions now fail with a clear
  `KubectlNotInstalled` error instead of working. I had earlier described the removal as
  affecting only approved actions; that was wrong, the read-only tools use kubectl too.
- **Follow-up (not done):** reimplement those paths against the Kubernetes API using the agent's
  existing read-only service account, or restore kubectl once a patched release exists.

## 2026-12-21 — Production preparation: gate, Secret helper, chart guards
- **Readiness gate in Python, not bash.** In PowerShell `bash` is the WSL shim and fails (no
  distribution installed), so the gate is `scripts/prod_readiness.py` with a PowerShell wrapper that
  finds `.venv\Scripts\python.exe`, helm and kubectl itself. The bash wrapper remains for Linux/CI.
- **Identity, not reachability.** The gate and the Secret helper require the context's API server
  to equal a server URL the human confirmed out-of-band, and refuse kind/loopback/Docker-Desktop
  targets before contacting anything. A cluster that merely answers is not "verified".
- **Secrets are never read.** The gate lists only Secret type and key names (go-template); the
  helper pipes manifests to `kubectl apply --server-side` so no file or last-applied annotation
  holds the data. The helper's real apply path has not run against any cluster.
- **Placeholders are checked in values, not text.** Comments that mention `__REPLACE_ME__` no
  longer keep the gate blocked once the real values are filled in.
- **`--skip-network` blocks.** Skipping the registry/DNS/OIDC lookups can never yield a pass.
- **Prod chart guards:** plaintext Kafka (`allowPlaintext` or a non-TLS protocol), `http://` or bare
  `https://` OIDC/auth-proxy issuers and `http://` CORS origins now fail the render in prod; a
  `values.schema.json` rejects unknown keys and wrong types. `helm template`, not `helm lint`, is
  the gate: lint turns `fail()` into an INFO line and exits 0.
- **Collector image names its registry** (`docker.io/otel/...`, same digest), so the gate's
  "explicit registry" rule holds for every image the chart ships.
- **Predictor scaling not changed.** One spans partition means one active predictor; replicas
  are standbys. The active-active design (partial-window builders + reducers) needs an owner
  decision and benchmarks; it is tracked in SCALABILITY_PLAN.md / PRODUCTION_READINESS.md.

## 2026-12-22 — Vercel deployment of the web front end
- **Only the static front end goes to Vercel.** Kafka, the predictor, PostgreSQL and the agent
  need long-running processes and a cluster; Vercel runs static files and short functions. The
  Vercel site is the recorded-run dashboard plus the opening reel; live mode points at an API that
  runs elsewhere (`VITE_API_URL`, `VITE_AGENT_URL`, https only).
- **`dist/config.json` is written at Vercel build time** (`scripts/write-static-config.mjs`), with
  the same values the app would fall back to. Without it every page load logged a 404 for
  `/config.json`. The Docker image still deletes it: there the deployment mounts its own file.
  An invalid or plain-http endpoint fails the build instead of shipping a broken live mode.
- **The opening reel is built, not hand-maintained.** Its sources moved from the ignored
  `.local/` folder to `web/opening/src/`; `scripts/build-opening.mjs` (Node, so Vercel's build
  image can run it, replacing a Python script) compiles Tailwind 3.4.17 at build time instead of
  the Play CDN (which compiles in the browser and warns it is not for production), vendors
  three.js r128 and the fonts from pinned npm packages, and moves the JavaScript into an external
  file. Result: no inline scripts and no third-party origins, so the page runs under the
  dashboard's unchanged CSP (`script-src 'self'`). Asset names carry a content hash and are cached
  as immutable. A `--standalone` mode still writes the single-file version
  (`opening/traceguard_opening.html`), with three.js from cdnjs pinned by Subresource Integrity.
- **The opening page's backend bridge now matches the real API.** It used `/api/v1/health` and
  `/api/v1/work/start`, which do not exist. It now takes an API base URL (from `config.json`, as
  the dashboard does), pings the real `{base}/healthz`, and labels `/v1/work/start` and the two
  other documented endpoints as a *proposed* contract. On a hosted page with no API configured it
  sends nothing (no failing requests, no browser local-network prompt) and shows "No backend".
- **Two Vercel configs, one checker.** `web/vercel.json` (Root Directory = web) and a root
  `vercel.json` (repo imported as-is) must stay identical in headers and rewrites;
  `npm run check:vercel` enforces it in CI. A root `.vercelignore` uploads only `web/`, so a CLI
  deploy from the root never sends `.local/` (local keys), data, models or virtualenvs.
- **Not verified:** a real Vercel deployment (no account or token here). Checked instead: the
  exact Vercel build command, and the output served by a local emulation of the `vercel.json`
  headers in headless Chrome.

## 2026-12-26 — Standalone `frontend/` folder and a live console view
- **Owner's request:** a separate frontend directory at the repository root that talks to the
  backend. `frontend/` is the opening reel and System Console as plain static files (`index.html`,
  `css/`, `js/` one file per part, `fonts/`, `js/vendor/three.min.js`), runnable from any static
  server with no build step and no CDN.
- **Generated, not a fork.** `frontend/` is written by `npm run build:opening:split` from the same
  `web/opening/src/` parts as the hosted `/opening/` page and the single-file copy, so the three
  cannot drift; CI rebuilds it and fails on any difference. Moving the whole `web/` app instead was
  rejected: the Dockerfile, Helm chart, CI and both Vercel configs point at `web/`.
- **New console view 06 · Live TraceGuard (`47-live.js`) uses only real endpoints:** API `/predict`,
  `/history`, `/health`; agent `/incidents`, `/incidents/{id}`, `/approvals`, `/tasks`, plus the two
  operator actions (approve/reject, task done). Views 00-05 stay a labelled simulation; on view 06
  the command-bar pill reads "Live data" and the simulation's controls are hidden. An unreachable
  service leaves its panels empty with the reason; no number is filled in.
- **Browser-side resilience, as the engineering rules ask of outbound calls:** reads time out at
  5 s and retry twice with exponential backoff and jitter; a per-service circuit breaker pauses
  calls for 15 s after 3 failed polls; every request carries an `X-Request-ID` (the services log
  it). Decisions are not retried: the agent answers 409 to a repeated decision, so a double click
  cannot run an action twice. Approving asks for confirmation first, since it runs a reversible
  cluster action. The agent base URL resolves like the API's (`config.json` `agentBaseUrl`,
  a saved value, or `http://localhost:8001` on a local page).
- **Honesty:** agent briefs show their planner (`Deterministic planner · no LLM` or `LLM planner
  (Claude)`), and mitigation text is labelled an untested suggestion.
- **Checked:** the browser suites (opening, modals, console, integration, XSS) pass with 0 errors on
  the single file, the hosted page under the Vercel CSP and `frontend/`, at 1440 and 390 px; the new
  live suite (mocked API and agent: rendering, HTML escaping, approve and task-done calls, retries,
  circuit breaker, no-backend state) passes on the hosted page and `frontend/`. Against the running
  API and agent, `frontend/` showed real predictions for all 10 services and the agent's incidents;
  during `make demo` the view showed a real alert (failure probability 98.1%) and the agent's brief,
  labelled "Deterministic planner · no LLM". CI on `main` (8d3a018) rebuilt `frontend/` on Linux
  with no difference.
- **Follow-ups found by those checks:** `frontend/` no longer requests a `config.json` it does not
  have (a `<meta name="traceguard-config" content="">` tag; a hosted copy can point it at a file),
  and a poll requested while one is running now runs right after it, so a saved URL shows at once.

## 2026-12-26 — Root `vercel.json` uses Vercel services (one public `web` service)
- **Owner's request:** deploy as a Vercel project with services. Vercel's suggested config named
  five services (`relay-*`, `vexreach-*`) that do not exist in this repository, so it was not used.
- **Chosen:** one service, `web` (root `web/`, Vite, `npm ci`, `npm run build:vercel`, output
  `dist`, the same headers and favicon rewrite as `web/vercel.json`), made public by the
  catch-all `/(.*)` rewrite. `web/vercel.json` stays for Root Directory = web, which does not
  depend on a beta feature. The owner confirmed this shape before it was applied.
- **No bindings.** Bindings inject a service's internal URL into server-side code only. The
  dashboard and the opening page call the API and agent from the browser, using `config.json`.
  The one server-side call (agent → API, `TG_API_URL`) stays on Kubernetes: both backends run
  Kafka consumers (Vercel's docs send those to Daemons), the API needs model files that are never
  committed, and agent approvals run kubectl against the cluster.
- **`frontend/` not added as a second service:** it is the same page as `/opening/`, and Vercel
  passes the full path (`/frontend/...`) to a service, so it would need a prefix rewrite whose
  behaviour for a plain static folder the docs do not describe.
- **Checked:** both configs validate against Vercel's published schema (a broken copy is
  rejected); `npm run check:vercel` passes and fails, with the right message, on six broken
  variants (top-level build key, header drift, catch-all not last, unknown service, bad binding,
  missing root). **Not verified:** a real Vercel build or `vercel dev` (no CLI or account here).
