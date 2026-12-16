# TraceGuard

**Predicting microservice failures from distributed traces before users notice.**

## The problem
In a microservice system, one slow or broken service spreads its trouble to everything that
calls it, and the user-facing SLO breaks. Typical alerts fire on static thresholds once the SLO
is *already* broken. TraceGuard watches OpenTelemetry traces from a real microservice app
(Google's Online Boutique on Kubernetes), learns what the minutes *before* an SLO breach look
like across the service call graph, and raises an alert about a minute ahead, with a suggested
first action for the on-call engineer.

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
make test lint
```

### Web dashboard (Vercel)
`web/` is a static Vite + React app. It shows a **recorded run** (real artifacts exported from
`results/` and `data/` by a script and labelled "RECORDED RUN" with their source) and an optional
**live mode** that polls a running TraceGuard API.

```bash
.venv/Scripts/python scripts/export_dashboard_data.py --run full   # refresh web/public/data/*.json
cd web && npm ci && npm run dev                                       # http://localhost:5173
npm run build                                                         # static site in web/dist
```

Deploy on Vercel: import the repo, set **Root Directory = `web`** (`web/vercel.json` sets the
Vite build, `npm ci`, output `dist`). Optional env var **`VITE_API_URL`** = the public URL of
your API for live mode (e.g. a `cloudflared tunnel --url http://localhost:8000` URL; the API
sends CORS headers, and `TG_CORS_ORIGINS` can restrict them to your Vercel domain). Without it, the
Live tab has a box to paste an API URL; the recorded tabs need no backend.

## Results
See [RESULTS.md](RESULTS.md) for the full tables, plots and an honest discussion.

*(The headline table is filled in from `results/full/results_table.md` once the full run finishes.)*

## Repository map
| path | what |
|---|---|
| `traceguard/collect/` | OTLP decoding, 10 s window aggregation, Kafka consumer, collection orchestrator |
| `traceguard/faults/` | Chaos Mesh fault injector (ramping faults, ground-truth log) |
| `traceguard/data/` | dataset builder (features, SLO labels, splits) and dataset report |
| `traceguard/models/` | baselines, LSTM/GRU, call-graph Transformer, training runner |
| `traceguard/evaluation.py` | the metrics every model is scored with |
| `traceguard/serve/` | live predictor and FastAPI service |
| `deploy/` | kind config, Kubernetes manifests, Compose, Prometheus, Grafana |
| `docs/` | brief, decisions log, interview notes, figures |

## Limitations
- One app, one laptop-sized cluster and synthetic load: patterns may not carry over to
  production traffic without retraining.
- Faults are injected and ramp by design. Real incidents can be more abrupt or slower.
- 3 of 10 app services (cart, shipping, ad) emit no spans of their own in Online Boutique
  v0.10.7. They are observed only through their callers' client spans.
- Abrupt failures (pod crash, OOM kill) give little or no trace precursor, so early warning is
  often impossible for them.
- Mitigation suggestions are heuristics for a human. They are not automated and not tested to
  prevent failures.

## Future work
- Add metrics and logs (CPU, memory, restarts) alongside traces. Memory-leak failures are
  invisible in traces until the crash.
- Instrument the missing services (Java agent for adservice; rebuild cart/shipping with OTel).
- Root-cause ranking: which service to blame, evaluated against the fault log.
- Test mitigations in closed loop (e.g. auto-scale on alert) and measure whether breaches are
  actually avoided.
- Train on multiple apps (e.g. DeathStarBench) to test cross-application transfer.

## Docs
[docs/BRIEF.md](docs/BRIEF.md) · [PLAN.md](PLAN.md) · [docs/DECISIONS.md](docs/DECISIONS.md) ·
[docs/INTERVIEW_NOTES.md](docs/INTERVIEW_NOTES.md) · [RESULTS.md](RESULTS.md)
