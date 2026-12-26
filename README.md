# TraceGuard

**Predicting microservice failures from distributed traces before users notice.**

## The problem
In a microservice system, one slow or broken service spreads its trouble to everything that
calls it, and the user-facing SLO breaks. Typical alerts fire on static thresholds once the SLO
is *already* broken. TraceGuard watches OpenTelemetry traces from a real microservice app
(Google's Online Boutique on Kubernetes), learns what the minutes *before* an SLO breach look
like across the service call graph, and raises an alert about a minute ahead, with a suggested
first action for the on-call engineer.

On top of the predictor sit:
- an **incident agent** that gathers evidence with read-only tools and writes a cited brief;
- **workflows** (customer notices, team tasks with escalation, a postmortem from the audit log);
- a read-only **MCP server**;
- **RefundGuard**, a refund-claim triage model evaluated on synthetic claims.

`make eval` scores all of it in one report.

## Architecture

```mermaid
flowchart LR
  subgraph kind["kind Kubernetes cluster"]
    LG[loadgenerator<br/>30 simulated users] --> FE[frontend]
    FE --> PC[productcatalog] & CUR[currency] & CART[cart] & REC[recommendation] & CO[checkout] & SH[shipping] & AD[ad]
    CO --> PAY[payment] & EM[email]
    CM[Chaos Mesh<br/>ramping faults] -. inject .-> PC & CUR & CART & CO
    FE & PC & CUR & REC & CO & PAY & EM -- OTLP spans --> OC[OTel Collector]
  end
  subgraph compose["Docker Compose (same Docker network)"]
    OC --> J[Jaeger<br/>trace UI]
    OC --> K[(Kafka<br/>otlp_spans)]
    K --> C[collector consumer<br/>10 s windows → Parquet]
    K --> API[TraceGuard API<br/>FastAPI + Transformer]
    API -- /metrics --> P[Prometheus] --> G[Grafana<br/>early-warning dashboard]
    API -- traceguard.alerts --> AG[incident agent<br/>tools, verifier, approvals,<br/>audit log, workflows]
  end
  C --> DS[dataset + labels<br/>time splits] --> TR[training:<br/>baselines, LSTM/GRU,<br/>call-graph Transformer] --> API
```

## Quickstart
Requirements: Docker (16 GB memory allocated), kind, kubectl, helm, Python 3.12, uv (or pip),
GNU make. On Windows, run everything from **Git Bash**.

```bash
make venv     # Python 3.12 virtualenv with pinned deps
make up       # kind cluster + Online Boutique + OTel + Chaos Mesh + Kafka/Jaeger/Prometheus/Grafana + API
make demo     # inject a ramping fault; watch the alert fire on Grafana before the SLO breaks
make down     # remove everything
```

| what | where |
|---|---|
| Grafana dashboard | http://localhost:3000/d/traceguard |
| Shop | http://localhost:18080 |
| Jaeger | http://localhost:16686 |
| API | http://localhost:8000/health · /predict · /metrics |

Reproduce the research pipeline:

```bash
make collect-full          # ~8 h: normal traffic + randomized fault episodes (background)
make dataset RUN=full      # windows → labeled tensor + splits
make report  RUN=full      # dataset report → results/full/dataset_report.md
make train   RUN=full      # all models, 3 seeds, same splits
make results RUN=full      # results table + plots
make rootcause-rules RUN=full  # compare root-cause ranking rules (chosen on dev incidents)
make eval    RUN=full      # one report: results/eval/report.md + report.json
make test lint
```

### Production deployment

The kind + Compose workflow above is for local demos only. Production uses the Helm chart in
[`deploy/helm/traceguard`](deploy/helm/traceguard) and requires external Kafka, PostgreSQL, an
OIDC provider, TLS/Ingress, and Prometheus. See [`docs/PRODUCTION.md`](docs/PRODUCTION.md) and
copy one of the `values-*.example.yaml` files to a private values file before installing.

### Incident agent, MCP server, RefundGuard

```bash
make agent        # agent service on http://127.0.0.1:8001 (reads traceguard.alerts; set TG_WORKFLOWS=1 for workflows)
make agent-once   # investigate the current live state once and print the brief
.venv/Scripts/python -m traceguard.mcp_server              # read-only MCP server over stdio
.venv/Scripts/python -m traceguard.refundguard.evaluate    # RefundGuard on synthetic claims
```

No LLM key is configured, so the agent runs a **deterministic planner** and labels its briefs
that way. To use Claude instead, sign in with `ant auth login` (or set `ANTHROPIC_API_KEY`),
then set `TG_AGENT_LLM=1` (and `TG_WORKFLOW_LLM=1` for LLM-written notices). The model comes from
`LLM_MODEL`. All settings are listed in [.env.example](.env.example).

### Web dashboard (Vercel)
`web/` is a static Vite + React app. It shows a **recorded run** (real artifacts exported from
`results/` and `data/` by a script and labelled "RECORDED RUN" with their source) and an optional
**live mode** that polls a running TraceGuard API.

```bash
.venv/Scripts/python scripts/export_dashboard_data.py --run full   # refresh web/public/data/*.json
cd web && npm ci && npm run dev                                       # http://localhost:5173
npm run build                                                         # static site in web/dist
```

Deploy on Vercel: import the repo. Either set **Root Directory = `web`** (recommended) or leave
the repository root: `/vercel.json` then uses Vercel services (beta) with one public service,
`web`, mounted at `/`, which runs the same build. Details,
headers and the build output are in [web/README.md](web/README.md).

Optional **build-time** variables (redeploy after changing them; both must be `https://` URLs, the
build fails otherwise): **`VITE_API_URL`** = public URL of your API for live mode (for example a
`cloudflared tunnel --url http://localhost:8000` URL; the API sends CORS headers and
`TG_CORS_ORIGINS` can restrict them to your Vercel domain) and **`VITE_AGENT_URL`** = public URL of
the incident agent (Incidents tab). Without them the site opens in Recorded mode; the Live tab has
a box to paste an API URL, and the recorded tabs need no backend. The animated intro is served at
`/opening/` (its console is simulated and labelled so, except view 06, below).

### Standalone frontend (`frontend/`)
`frontend/` is the opening reel and System Console as plain static files (`index.html`, `css/`,
`js/`, `fonts/`), with no build step and no CDN. Console view **06 · Live TraceGuard** talks to the real
backend over HTTP: predictions, history and per-service risk from the API (`/predict`, `/history`,
`/health`), and incidents, briefs, pending approvals and follow-up tasks from the incident agent
(`/incidents`, `/approvals`, `/tasks`), where an operator can approve or reject an action and close a
task. The other console views stay a labelled simulation.

```bash
make up && make agent                       # API on :8000, agent on :8001
cd frontend && python -m http.server 5173   # open http://localhost:5173 -> System Console -> 06
```

It is generated from `web/opening/src/` by `npm run build:opening:split` (in `web/`); CI fails if the
committed copy differs from a fresh build. More in [frontend/README.md](frontend/README.md).

## Results
8.0 h of traces, 51 injected fault episodes, 40 SLO incidents. Test = the last, held-out part of
the run (time-based split). Mean ± std over 3 seeds, from `results/full/results_table.md`.

| model | test AUPRC (seen faults) | F1 | incidents warned | false alarms / h | AUPRC (unseen faults) |
|---|---|---|---|---|---|
| Static SLO-proximity rule | 0.349 | 0.426 | 100% | 13.6 | 0.153 |
| Isolation Forest | 0.434 ± 0.021 | 0.447 ± 0.018 | 75% | 16.6 | 0.143 ± 0.005 |
| LSTM | 0.429 ± 0.040 | 0.231 ± 0.131 | 33% | 2.0 | 0.131 ± 0.032 |
| GRU | 0.337 ± 0.079 | 0.131 ± 0.133 | 25% | 1.0 | 0.090 ± 0.021 |
| **Transformer (pre-trained + fine-tuned)** | **0.569 ± 0.058** | **0.540 ± 0.071** | 67% | 6.5 | **0.197 ± 0.051** |
| ablation: no pre-training | 0.579 ± 0.039 | 0.485 ± 0.118 | 67% | 11.5 | 0.137 ± 0.038 |
| ablation: no call-graph attention | 0.488 ± 0.056 | 0.352 ± 0.079 | 50% | 5.5 | 0.092 ± 0.034 |

The call-graph Transformer is the best model on seen fault types. Pre-training made no
measurable difference there (a tie with the ablation). On fault types never seen in training,
every model is weak: the Transformer warns before only 8% of those incidents. Serving: 3.8 ms
p50 model inference, 54 ms p50 for a full `POST /predict` (`results/latency.json`). The test
period holds only 4 incidents, so treat small differences as noise. Details, the live demo and
the before/after of the training fix are in [RESULTS.md](RESULTS.md).

**Beyond prediction** (from `results/eval/report.md`, produced by `make eval`):
- **Root cause.** The call-path ranking rule, chosen on 24 dev incidents, put the injected
  service first in 37.5% of them, against 12.5% for plain z-scores. Chance is 10%.
  - Test (seen faults): 2 of 4.
  - Unseen fault types: 1 of 9, no better than z-scores.
- **Incident agent.** It ran in two live demos.
  - The briefs were posted 5.8 s and 7.7 s after the incident opened.
  - Every statement cited evidence; none were removed.
  - It named the injected service in one of the two; in the other it named the caller (a miss).
- **RefundGuard (synthetic claims only).**
  - Adding behaviour and order signals to the video checks raised AUROC from 0.779 to 0.902 and
    flagged recall from 0.578 to 0.807.
  - Honest friction fell from 10.9% to 9.0%.

## Repository map
| path | what |
|---|---|
| `traceguard/collect/` | OTLP decoding, 10 s window aggregation, Kafka consumer, collection orchestrator |
| `traceguard/faults/` | Chaos Mesh fault injector (ramping faults, ground-truth log) |
| `traceguard/data/` | dataset builder (features, SLO labels, splits) and dataset report |
| `traceguard/models/` | baselines, LSTM/GRU, call-graph Transformer, training runner |
| `traceguard/evaluation.py` | the metrics every model is scored with |
| `traceguard/serve/` | live predictor, alert policy and FastAPI service |
| `traceguard/rootcause.py`, `rootcause_eval.py` | suspect ranking rules and their evaluation |
| `traceguard/agent/` | incident agent: tools, planners, verifier, approvals, audit log, workflows |
| `traceguard/mcp_server/` | read-only MCP server |
| `traceguard/refundguard/` | refund-claim triage, synthetic data and evaluation |
| `traceguard/eval_report.py` | `make eval` |
| `web/` | dashboard (recorded run, Results, Incidents, Refund queue, Live) |
| `frontend/` | standalone static frontend: opening reel + System Console, live view of the API and agent (generated from `web/opening/src`) |
| `deploy/` | kind config, Kubernetes manifests, Compose, Prometheus, Grafana |
| `docs/` | brief, decisions log, interview notes, figures |

## Limitations
- One app, one laptop-sized cluster and synthetic load: patterns may not carry over to
  production traffic without retraining.
- Faults are injected and ramp by design. Real incidents can be more abrupt or slower.
- 2 of 10 app services (cart, shipping) emit no spans of their own in Online Boutique v0.10.7
  (adservice was fixed with the OTel Java agent). They are observed only through their
  callers' client spans.
- Small evaluation: the seen-fault test period holds 4 SLO incidents and the unseen-fault one
  8, so per-incident numbers move in steps of 25% / 12.5% and differences between close models
  are within noise.
- Fault types never seen in training (packet loss, memory pressure) are mostly missed by every
  model: this is a detector of familiar failure patterns, not a general one.
- Abrupt failures (pod crash, OOM kill) give little or no trace precursor, so early warning is
  often impossible for them.
- Mitigation suggestions are heuristics for a human. They are not automated and not tested to
  prevent failures. Scale and rollback need a human's approval and were never executed in the demos.
- The incident agent was measured only with its deterministic planner, on 2 live incidents. The
  LLM planner is covered by tests with a mocked client, not measured.
- RefundGuard has no real claims data. Its numbers come from a simulator whose assumptions are
  written down in `traceguard/refundguard/data.py`.

## Future work
- Add metrics and logs (CPU, memory, restarts) alongside traces. Memory-leak failures are
  invisible in traces until the crash.
- Instrument the missing services (rebuild cart/shipping with OTel).
- Better root-cause ranking: the call-path rule helps on familiar faults but not on unseen
  ones (1 of 9), and it misses when the faulty service's own latency rises only a little.
- Test mitigations in closed loop (e.g. auto-scale on alert) and measure whether breaches are
  actually avoided.
- Train on multiple apps (e.g. DeathStarBench) to test cross-application transfer.

Production operations: see [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md),
[ARCHITECTURE.md](ARCHITECTURE.md), [SCALABILITY_PLAN.md](SCALABILITY_PLAN.md),
[SECURITY_CHECKLIST.md](SECURITY_CHECKLIST.md), [PERFORMANCE_TEST_PLAN.md](PERFORMANCE_TEST_PLAN.md),
[DISASTER_RECOVERY.md](DISASTER_RECOVERY.md), and [PRODUCTION_RUNBOOK.md](PRODUCTION_RUNBOOK.md).

## Docs
[docs/BRIEF.md](docs/BRIEF.md) · [PLAN.md](PLAN.md) · [docs/DECISIONS.md](docs/DECISIONS.md) ·
[docs/INTERVIEW_NOTES.md](docs/INTERVIEW_NOTES.md) · [RESULTS.md](RESULTS.md)
