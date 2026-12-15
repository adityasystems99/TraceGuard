# TraceGuard — Project Brief (reconstructed)

> **Note:** the original `TraceGuard-Prompt.txt` was empty (0 bytes) when the project started on
> 2026-12-15. The owner asked to proceed anyway. This brief is rebuilt from the owner's kickoff
> instructions. Anything not stated there is a design decision, recorded in `docs/DECISIONS.md`.
> If the original brief turns up, replace this file and reconcile PLAN.md.

## Goal
Predict microservice failures **before** they happen, using distributed traces. Run a real
microservice app (Online Boutique) on a local Kubernetes cluster (kind), collect OpenTelemetry
traces, inject faults, and train a model that raises an alert ahead of an SLO violation.
Show the alert live on a Grafana dashboard.

## Required parts (from the kickoff instructions)
1. **Platform:** Online Boutique on kind, traces through OpenTelemetry to Jaeger and Kafka.
2. **Fault injection:** a reproducible fault scheduler with a ground-truth log.
3. **Dataset:** labeled windows, a dataset report, time-based train/val/test splits with gaps,
   and a held-out test set of **fault types never seen in training**.
4. **Models, all on the same splits:** threshold rules, Isolation Forest, LSTM, GRU, and a
   **Transformer with call-graph attention that is self-supervised pre-trained, then fine-tuned**.
   Ablations: no pre-training, no call-graph attention.
5. **Serving:** a FastAPI inference service that reads live spans from Kafka and exposes
   `/health`, `/predict` and `/metrics`. Measure its latency.
6. **Demo:** `make up` brings everything up from a clean clone; `make demo` injects a fault and
   the model's alert fires on Grafana before the failure.
7. **Engineering:** unit tests, GitHub Actions CI, pinned dependencies, no secrets in the repo.
8. **Docs:** README (problem, Mermaid diagram, quickstart, results, limitations, future work),
   RESULTS.md (real numbers, plots, 4 resume bullets that use only measured numbers),
   docs/INTERVIEW_NOTES.md (every design choice in plain language).

## Rules
- Never invent numbers, results or citations. Report it honestly if a baseline wins.
- Mitigations are suggestions only. Don't claim they prevent failures unless that is tested.
- Keep code simple and readable.
