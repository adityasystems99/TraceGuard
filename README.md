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
  prevent failures.

## Future work
- Add metrics and logs (CPU, memory, restarts) alongside traces. Memory-leak failures are
  invisible in traces until the crash.
- Instrument the missing services (rebuild cart/shipping with OTel).
- Better root-cause ranking: the current "suspected service" heuristic is evaluated against the
  fault log but on very few incidents.
- Test mitigations in closed loop (e.g. auto-scale on alert) and measure whether breaches are
  actually avoided.
- Train on multiple apps (e.g. DeathStarBench) to test cross-application transfer.

## Docs
[docs/BRIEF.md](docs/BRIEF.md) · [PLAN.md](PLAN.md) · [docs/DECISIONS.md](docs/DECISIONS.md) ·
[docs/INTERVIEW_NOTES.md](docs/INTERVIEW_NOTES.md) · [RESULTS.md](RESULTS.md)
