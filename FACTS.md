# TraceGuard: verified facts

Collected 2026-12-26 from this repository at commit `4419dbd` (branch `feat/vercel-production-ready`,
identical to `origin/main`). Every item names its source. Nothing here is estimated; where the repo
cannot confirm something it says **UNKNOWN – ask Aditya**.

## What it does (2–3 lines)

TraceGuard predicts microservice SLO failures up to 60 s before they happen, using distributed traces
from Google's Online Boutique demo shop (11 services) running on a local kind cluster. Traces flow
OpenTelemetry Collector → Kafka → 10 s per-service windows → models (rules, Isolation Forest, LSTM,
GRU, a call-graph Transformer). A FastAPI service serves live predictions, and an incident agent writes
evidence-cited briefs. Source: `CLAUDE.md` (Architecture), `docs/BRIEF.md`, `README.md`.

## What I built personally

- **Git authorship:** 45 commits on `main`. All 45 are authored by the single identity
  `Aditya99999999999999`, from 2026-12-15 to 2026-12-22.
  Source: `git shortlog -sne --all` → `45 Aditya99999999999999`; `git rev-list --count HEAD` → 45.
- **AI co-authorship (important for honest wording):** 41 of the 45 commit messages carry a
  `Co-Authored-By: Claude …` trailer (35 Opus, 5 Sonnet, 1 Haiku). One also carries a Copilot trailer.
  Source: `git log --format='%(trailers:key=Co-Authored-By,valueonly)' | sort | uniq -c`.
- **What the Claude Code session logs show:** they hold the briefs and instructions Aditya gave, for
  example the master brief (`TraceGuard-Prompt.txt`, 2026-12-15), the extended phase-by-phase build
  plan (2026-12-17), the production-readiness and Vercel tasks (2026-12-19 to 2026-12-22), and approval
  messages ("yes commit these changes", "push it"). Most code was written by Claude Code from those
  briefs. Source: user messages extracted from `~/.claude/projects/c--Users-KIIT-Projects-TraceGuard/*.jsonl`.
- **Design decisions recorded as the owner's:**
  - The failure label uses frontend p99 (`docs/DECISIONS.md`, "Failure label uses frontend p99
    (owner's requirement)").
  - Approval to add the OpenTelemetry Java agent to adservice ("fixed (owner approved, 2026-12-15)").
  - Running without an LLM API key, so the live agent uses a deterministic planner ("owner's choice",
    `CLAUDE.md`, AI rules).
  - Keeping Online Boutique instead of building "ShopLite" (`CLAUDE.md`, Architecture).
- **Size of what was built** (tracked files, excluding `package-lock.json` and the generated
  `opening/traceguard_opening.html`): Python 16,554 lines; TS/TSX 3,304; JS/MJS 5,374; YAML 4,148.
  There are 25 Python files under `tests/`. Source: `git ls-files "*.<ext>" | xargs cat | wc -l`.
- Which parts Aditya wrote or reviewed by hand, line by line: **UNKNOWN – ask Aditya.**

## Verified numbers (with sources)

### Test suites (run 2026-12-26)

| suite | result | source |
|---|---|---|
| Python (pytest) | **416 passed, 44 skipped, 0 failed** in 154.51 s | `.venv/Scripts/python -m pytest -q` → `logs/pytest-facts.log` |
| Web unit tests (`node --test`) | **5 passed, 0 failed** | `cd web && npm test` → `logs/webtest-facts.log` |

All 44 skips have the same reason, `TG_TEST_DATABASE_URL not set`: they need a PostgreSQL test
database (`pytest -rs`).

### CI on GitHub

Run 51169195951 on `main` at `4419dbd` (2026-12-22) concluded **success**. All 8 jobs passed:
images, secrets, powershell, web, helm, test, rules, scripts. Source: GitHub REST API
`/repos/adityasystems99/TraceGuard/actions/runs/51169195951/jobs`, queried in this session.

### Dataset (`full` run). Source: `results/full/dataset_report.md`, built by `python -m traceguard.data.report`

- 2,886 ten-second windows over 8.02 h; 100.0% of windows observed.
- 51 injected fault episodes; 40 SLO incidents; 376 failing windows.
- Lookback 180 s; prediction horizon 60 s.
- Fault types: cpu-stress, net-delay and pod-failure are in train and test. net-loss and mem-stress are
  held out as unseen types.
- Splits: train 1,212 samples (111 positive) · val 519 (16) · test 239 (24) · test_unseen 451 (35).
  The splits are time-ordered, with 240 s gaps between them.

### Prediction results. Source: `results/full/results_table.md`, built by `python -m traceguard.results` (mean ± std over 3 seeds; commit `42a002b`)

Test set, seen fault types:

| model | AUPRC | F1 | incidents warned | median lead (s) | false alarms / h |
|---|---|---|---|---|---|
| Static SLO-proximity rule | 0.349 | 0.426 | 100% | 35 | 13.6 |
| Isolation Forest | 0.434 ± 0.021 | 0.447 ± 0.018 | 75% | 60 | 16.6 ± 1.2 |
| LSTM | 0.429 ± 0.040 | 0.231 ± 0.131 | 33% ± 12% | 27 ± 12 | 2.0 ± 1.9 |
| GRU | 0.337 ± 0.079 | 0.131 ± 0.133 | 25% ± 20% | 22 ± 12 | 1.0 ± 1.4 |
| **Transformer (pre-trained + fine-tuned)** | **0.569 ± 0.058** | **0.540 ± 0.071** | 67% ± 12% | 60 ± 0 | 6.5 ± 1.9 |
| ablation: no pre-training | 0.579 ± 0.039 | 0.485 ± 0.118 | 67% ± 12% | 57 ± 5 | 11.5 ± 9.1 |
| ablation: no call-graph attention | 0.488 ± 0.056 | 0.352 ± 0.079 | 50% | 43 ± 6 | 5.5 ± 7.8 |

Honest caveats, read from the same table:

- **Pre-training did not help AUPRC on the seen test set.** The "no pre-training" ablation scored
  0.579 against 0.569 for the full model. The full model did have the higher F1 (0.540 vs 0.485) and
  fewer false alarms (6.5/h vs 11.5/h).
- **Unseen fault types are weak for every model.** The Transformer reaches AUPRC 0.197 ± 0.051 and
  warns of 8% ± 6% of incidents. The z-score rule warns of 75%, but at 20.0 false alarms per hour.
- The seen test set holds only 4 incidents (12 when pooled over 3 seeds). Source:
  `results/eval/report.md`, early-warning table.
- Model size: the Transformer has 31,694 parameters and trained in 1,053 s on CPU. Its inference is
  2.76 ms p50 / 5.81 ms p95 per window.
- Time-to-failure MAE is 52 ± 3 s for the Transformer, against 74 s for a naive median predictor (seen
  test set).

### Root cause. Source: `results/eval/report.md` (`make eval`, commit `a9143cc`)

The "call-path" ranking rule was chosen on dev incidents (chance top-1 = 0.10):

| split | n | top-1 | top-3 |
|---|---|---|---|
| dev | 24 | 0.375 | 0.542 |
| test (seen) | 4 | 0.500 | 0.500 |
| test_unseen | 9 | 0.111 | 0.444 |

### Serving latency. Source: `results/latency.json` (measured 2026-12-17; model transformer_s2; client on the same Windows machine; n = 300 each)

- POST `/predict` round trip: p50 54.363 ms · p95 62.837 ms · p99 75.206 ms.
- Model inference inside the container: p50 3.77 ms · p95 9.259 ms · p99 21.596 ms.
- GET `/predict` round trip: p50 3.218 ms · p95 5.652 ms.

### Live demos. Source: `results/demo/*.json` via `results/eval/report.md`

There were 6 `make demo` runs, each injecting net-delay into productcatalogservice. The sustained alert
fired 90–120 s before the SLO incident, and the confident alert 60–80 s before. Per-run values:

| run | sustained lead (s) | confident lead (s) |
|---|---|---|
| 1 | 120 | 60 |
| 2 | 90 | 80 |
| 3 | 120 | 80 |
| 4 | 100 | 70 |
| 5 | 110 | 70 |
| 6 | 100 | 60 |

### Incident agent (live). Source: `results/eval/report.md`, `results/live/phase9_agent_incident.json`, `results/live/phase10_incident.json`

The live runs used the **deterministic planner only, not an LLM**. No API key is configured.

| incident | tool calls | statements kept / removed | incident opened → brief | root cause named |
|---|---|---|---|---|
| 1 | 11 | 8 / 0 | 7.7 s | recommendationservice vs injected productcatalogservice: **miss** |
| 2 | 10 | 8 / 0 | 5.8 s | **correct** |

In both incidents the agent requested 1 approval, and 0 were executed.

### RefundGuard. Source: `results/refundguard/report.md`

These results use **SYNTHETIC** claims (6,000 generated claims, 10% fraud, split 3,600/1,200/1,200).
They are not real-world accuracy.

| test metric | video signals only | all signals |
|---|---|---|
| AUROC | 0.7787 | 0.9024 |
| Fraudulent claims approved | 0.422 | 0.1927 |
| Honest claims flagged | 0.1091 | 0.0898 |

### Security scans

On 2026-12-22, both container images passed Trivy 0.77.0 with exit 0 under HIGH/CRITICAL and
`--ignore-unfixed`. The web image reported 0 vulnerabilities on Alpine 3.24.2, and the API image
reported 0. CI job `images` was green. Source: `PLAN.md` (commit `4419dbd`) and the CI run above.

## Bugs found and fixed

Commits whose messages mention fix, bug, revert, regression, wrong or broken, from
`git log -i -E --grep='fix|bug|revert|regression|wrong|broken'` (17 in total):

`4419dbd 09788fa f661a60 75f1ea9 6156f65 71945ed d95a515 16caba7 d660153 9140773 5057c56 f7865ab 6f0fe79 064c759 0c5e66b dc21e98 ce5827f`

Several of these match only because of words such as "fixture" or "fallback". The five most
substantive follow.

1. **Kafka consumer replayed old spans and corrupted windows (`0c5e66b`, 2026-12-15).**
   - *Problem:* the consumer group id came from the output folder name. A second collection therefore
     joined the old group and resumed from its old offset. Windows closed on wall-clock time while the
     backlog was still being read, which produced incomplete windows and 11,393 late-dropped spans.
   - *Fix:* each process gets a fresh group id (`tg-collect-…-<time>`).
   - *Fix:* a new `WindowAggregator.clock()` closes windows on span time while the consumer catches
     up, and on wall-clock time once it has caught up, so real outages still produce empty windows.
   - *Test:* `test_clock_uses_span_time_while_catching_up` in `tests/test_collect.py`.
   - *Data:* the bad range was deleted from `data/short`.
   - Sources: `traceguard/collect/consumer.py`, `traceguard/collect/windows.py`, `docs/DECISIONS.md`.
2. **`.gitignore` silently hid two core packages (`ce5827f`, 2026-12-15).**
   - *Problem:* the unanchored patterns `data/` and `models/` matched `traceguard/data/` and
     `traceguard/models/`. Those packages were never committed, and ruff skipped them because it
     honours `.gitignore`.
   - *Fix:* anchored patterns (`/data/`, `/models/`, `/logs/`). The commit adds the missing packages
     (+966 lines).
   - *Same commit:* the Windows cp1252 default encoding crashed when writing "→" or "±", so all text
     file I/O was forced to UTF-8.
3. **Two 8-hour data collection runs were lost to laptop sleep (`064c759`, `6f0fe79`, 2026-12-16).**
   - *Problem, first run:* idle sleep stopped the run with 0 episodes.
   - *Problem, second run:* the laptop supports only Modern Standby, so `ES_SYSTEM_REQUIRED` was not
     enough. 960 of 1,023 windows were empty and would have looked like fake traffic-collapse incidents.
   - *Fix:* `SetThreadExecutionState` with `ES_DISPLAY_REQUIRED`, plus a suspend-aware clock.
   - *Fix:* the dataset builder masks every recorded suspend as missing data (`mask_suspends`, unit-tested).
   - Source: `docs/DECISIONS.md` (two 2026-12-16 entries), `traceguard/collect/run_collection.py`.
4. **Loopback-only port binding broke `localhost:8000` (`aaae512` → `16caba7`, 2026-12-19).**
   - *Problem:* binding the published ports to loopback broke the API. The kind Docker network has
     IPv6, so Docker forwarded `[::1]` over IPv6, but uvicorn's `0.0.0.0` bind is IPv4-only. A `[::1]`
     mapping to the IPv4-only kind cluster also accepted connections and then dropped them.
   - *Fix:* the API starts with `--host ""`, which opens one socket per address family, and the kind
     config binds only `127.0.0.1`.
   - *Test:* checked at the HTTP level. Loopback addresses answered and LAN addresses were refused.
   - Source: commit message, `deploy/compose.yaml`, `deploy/kind/kind-config.yaml`.
5. **Container CVEs blocked the CI security gate (`6156f65`, `75f1ea9`, 2026-12-21).**
   - *Backend image:* every pinned kubectl (v1.33.13, v1.34.13, v1.35.12) carried unfixed HIGH
     vulnerabilities. kubectl was removed from the image, and the agent tools that used it now fail
     with a clear `KubectlNotInstalled` error (tests in `tests/test_approvals.py`).
   - *Dashboard image:* the base image shipped nginx 1.30.6-r1 with six CVEs (4 CRITICAL, 2 HIGH). The
     Dockerfile now installs Alpine's `nginx=1.30.9-r0` and fails the build if the version is wrong.
   - *Checker:* `scripts/ci/check_nginx_patch.py` refuses to accept a clean Trivy result alone as proof
     of a fix.
   - Source: commit messages, `web/Dockerfile`, `docs/DEPLOYMENT.md`.

A training bug was also found and fixed (it doesn't use any of the keywords, so it is not in the list
above):

- **v1 neural models were effectively trained for one epoch.** Validation PR-AUC peaked at epoch 0 and
  early stopping restored those weights.
- **Fix (protocol v2):** forward-chaining cross-validation picks the epochs and thresholds, with
  batch 32 / lr 3e-3. It also adds a train/serve skew integration test.
- v1 results are kept in `results/full-v1/` for comparison.
- Source: `docs/DECISIONS.md` ("Training protocol v2"), commit `bd09419`.

## AI tool usage and AI errors caught

- **How AI was used:** Claude Code (Opus 5.5, Sonnet 5.5, Haiku 5.5) wrote most of the code from
  Aditya's briefs, in six local sessions dated 2026-12-15 to 2026-12-26. Source: session logs and the
  commit trailers above.
- **Direct corrections from Aditya:** the session logs contain no message where Aditya points out a
  specific wrong output. The errors below were caught by CI, by tests, or by the AI's own verification
  steps. Aditya's role was asking for those checks ("check the CI run on GitHub", 2026-12-21).

Three AI errors with evidence:

1. **2026-12-21: CI config the AI wrote referenced a GitHub Action tag that does not exist.**
   - The `images` job failed in "Set up job", because the tag `trivy-action@0.28.0` should have been
     v-prefixed.
   - It was caught by the GitHub Actions run after Aditya asked for a CI check, and fixed in `d95a515`.
   - The next run then failed on the action's nested `setup-trivy@v0.2.1`, which also could not be
     resolved. That was fixed in `71945ed` by installing the Trivy CLI directly, pinned by SHA-256.
2. **2026-12-19: an AI-made network change broke the running API.**
   - Commit `aaae512` broke `localhost:8000`.
   - It was caught by HTTP-level testing and fixed the same day in `16caba7`, whose commit message
     says "The first loopback change broke localhost:8000".
3. **2026-12-21: the AI stated a wrong security-fix version.**
   - A draft of `docs/DEPLOYMENT.md` said the upstream nginx fix was 1.31.9 and that "1.30.7-r0" was
     only an Alpine revision. Both were wrong.
   - It was caught by reading nginx.org's advisories, which list 1.30.7+ as fixed, and corrected before
     commit. The correction is recorded in `docs/DEPLOYMENT.md` and in commit `75f1ea9`.
   - `git log -S '1.31.9'` shows no earlier commit with the wrong claim, so it was never committed.

Also in the current session (2026-12-22, from the session log):

- End-to-end browser tests failed after the API-bridge behaviour changed. Those tests encoded the old
  behaviour and were updated.
- The same tests exposed a real UX gap: with no backend configured, the health badge stayed "unknown".
  An explicit "No backend" state was added (commit `f661a60`).
- In an earlier reply this session, the AI misread CI JSON and said the `helm` job was still running.
  Re-parsing the JSON showed `images` was the running job, and the error was corrected in the next reply.

## Integrations

- **LLM API (Anthropic Messages API with tool use):**
  - `traceguard/agent/planners.py`: `LLMPlanner` runs a manual tool-use loop with
    `client.beta.messages.create(..., tools=...)`, handling `tool_use` and `tool_result` blocks. The
    model comes from `LLM_MODEL`.
  - `traceguard/agent/workflows.py`: also uses the SDK. SDK pinned at `anthropic==2.22.0` in
    `requirements.lock`.
  - **No API key is configured, so the LLM path is covered only by mocked tests and has never been
    measured live.** Source: `results/eval/report.md`, `CLAUDE.md`.
- **Agent tools:** 10 read-only tools in `traceguard/agent/tools.py`: get_risk,
  get_root_cause_ranking, query_traces (Jaeger), query_metrics (PromQL / Prometheus), search_logs,
  list_recent_deploys, list_config_changes, k8s_describe, search_runbooks and get_service_owner.
- **Approval-gated actions:** 2 reversible actions in `traceguard/agent/approvals.py`
  (`ACTIONS = ("scale_service", "rollback_deploy")`), executed only after a human approves.
- **MCP server:** `traceguard/mcp_server/server.py` exposes 5 tools annotated `READ_ONLY`: get_risk,
  get_root_cause_ranking, get_incident_brief, list_incidents and list_open_tasks.
- **Agent workflow and audit:** `traceguard/agent/loop.py`, `service.py`, `worker.py` and `store.py`
  (PostgreSQL audit log; migrations in `traceguard/agent/migrations`).
- **Data plane:** Kafka (`confluent-kafka==2.16.2`), OpenTelemetry Collector, Jaeger, Prometheus,
  Grafana, FastAPI (`fastapi==0.168.1`), PyTorch (CPU) and the Helm chart `deploy/helm/traceguard`.
  Source: `requirements.lock`, `CLAUDE.md`.
- **Front end:** React + Vite dashboard and a static intro reel (`web/`), configured for Vercel
  (`vercel.json`, `web/vercel.json`).

## Open questions for Aditya

1. Which parts did you write, design or review by hand, as opposed to accepting from Claude Code? 41 of
   45 commits carry a Claude co-author trailer, so resume wording should reflect this. **UNKNOWN – ask Aditya.**
2. Is the project deployed on Vercel, and at what URL? The session log has a message saying it was
   deployed, but no URL was ever provided (only `https://`). `PLAN.md` 14.5 is still open. **UNKNOWN – ask Aditya.**
3. Has the LLM planner ever been run with a real API key? The repo shows only mocked tests and
   deterministic live runs. **UNKNOWN – ask Aditya.**
4. Were the 44 PostgreSQL-dependent tests ever run with `TG_TEST_DATABASE_URL` set? No log in the repo
   shows it. **UNKNOWN – ask Aditya.**
5. Has the backend ever run in a real production cluster? The repo shows only a local kind deployment
   (`docs/DECISIONS.md`, 2026-12-21). **UNKNOWN – ask Aditya.**
6. A stale line in `docs/DEPLOYMENT.md` (line 194) still says the nginx fix is "Open on `main`; fix on
   the branch above". It has been on `main` since 2026-12-22. Should it be updated?
