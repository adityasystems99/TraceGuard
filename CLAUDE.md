# TraceGuard

Predicts microservice failures *before* they happen from distributed traces.
Full brief: [docs/BRIEF.md](docs/BRIEF.md). Work plan + STATUS: [PLAN.md](PLAN.md).
Decisions and fallbacks: [docs/DECISIONS.md](docs/DECISIONS.md).

## Architecture
- **kind cluster:** Online Boutique (11 services + loadgenerator), OpenTelemetry Collector,
  fault injection (Chaos Mesh, or kubectl patches as a fallback).
- **Docker Compose** (joined to the `kind` Docker network): Kafka (KRaft), Jaeger, Prometheus,
  Grafana, and the TraceGuard inference API.
- The collector sends spans to Jaeger (for viewing) and to the Kafka topic `otlp_spans`.
- `traceguard/collect`: Kafka consumer → 10 s per-service window aggregates → Parquet.
- `traceguard/faults`: fault scheduler, writes a ground-truth log (`data/faults.jsonl`).
- `traceguard/data`: features, labels (SLO breach within the horizon), time splits with gaps,
  a held-out unseen-fault-type test set, and the dataset report.
- `traceguard/models`: thresholds, IsolationForest, LSTM, GRU, and the call-graph Transformer
  (masked-reconstruction pre-training, then fine-tuning).
- `traceguard/serve`: FastAPI service (`/health`, `/predict`, `/metrics`) reading Kafka live.
- Extension (owner's build plan, 2026-12-17; phases 8-12 in PLAN.md): alert policy + Kafka
  `traceguard.risk` / `traceguard.alerts`, an incident agent (`traceguard/agent`), customer/team/
  postmortem workflows, an MCP server (`traceguard/mcp_server`), RefundGuard
  (`traceguard/refundguard`), a bigger eval (`make eval`) and the control-room UI (`web/`).
  ShopLite (the plan's own demo shop) is NOT built: Online Boutique stays (see DECISIONS).

## Commands (run in Git Bash on Windows; make lives in ~/bin)
- `make up` / `make down`: whole system. `make demo`: inject a fault and watch Grafana.
- `make test`: pytest. `make lint`: ruff.
- Python env: `make venv` (= `uv venv --python 3.12 .venv` + `uv pip sync requirements.lock --index-strategy unsafe-best-match`)
  (`.venv/Scripts/python` on Windows).

## Permanent rules
1. Never invent numbers, results or citations. Every number in docs comes from a file in
   `results/` produced by a script. If the Transformer loses, say so and explain why.
2. Mitigations are suggestions only. Never claim they prevent failures unless tested.
3. Keep code simple and readable. Explain each new concept in 2–3 plain sentences in
   docs/INTERVIEW_NOTES.md.
4. Verify for real (run commands, check pods, query APIs, run tests) before ticking a task.
5. Per task: implement → run → check its "done when" → tick it in PLAN.md → update STATUS → commit.
6. After 3 failed approaches, take the simplest working alternative and log it in DECISIONS.md.
7. Long jobs: do a short run first, then the full run in the background with logs in `logs/`.
8. Never commit data/, models/, .env, kubeconfig or secrets. Pin all dependencies.
9. Ask the owner only for admin rights, manual installs, passwords or money. Note it in STATUS.

## Engineering rules (from the build plan, applied to code we own)
- Every service: liveness and readiness endpoints (`/healthz`, `/readyz`).
- Every outbound call: timeout, retries with exponential backoff + jitter, circuit breaker.
- Every state-changing endpoint: idempotency key; repeating a request must not create duplicates.
- Consumers are idempotent. Degrade gracefully when a non-critical dependency is down.
- Structured JSON logs with trace_id where one exists; no print in services (CLIs may print).
- Config only from env vars; no secrets in code; keep `.env.example` current.

## AI rules (non-negotiable)
- The agent may call read-only tools freely. Reversible actions (scale, rollback) need human
  approval (UI button now; a Slack adapter can be plugged in). Destructive actions (delete
  data, force refunds/rejections) are never tools.
- Every claim in an agent output cites evidence (trace id, metric query, log line, deploy id)
  gathered by a tool call in the same incident; unsupported claims are removed.
- Hard limits per incident (tool calls, tokens, wall time) come from config.
- Every agent step (prompt, tool call, result, decision) goes to the audit log table.
- RefundGuard never auto-rejects: it can only approve, request more evidence, or send to a human.
- LLM outputs that drive code paths are validated with Pydantic; one retry, then a safe fallback.
- LLM: Anthropic Claude via the official SDK, model from `LLM_MODEL`. No API key is configured
  (owner's choice): tests use a mocked LLM, and the live agent falls back to a deterministic
  planner, labelled as such. Never present mocked or deterministic output as an LLM result.

## Hardware (measured 2026-12-15)
Ryzen 7 8840HS (8C/16T), 31 GB RAM (Docker gets 16 GB), 40 GB free disk, AMD iGPU, so no
CUDA: train on CPU and keep models small. Not admin. Python 3.12 for the project (3.14 is
the system default).
