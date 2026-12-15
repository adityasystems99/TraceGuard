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

---

## Kickoff instructions (verbatim from the owner, 2026-12-15)

### Quality bar (definition of DONE for the whole project)
- `make up` brings up the whole system from a clean clone; `make demo` injects a fault and
  shows the model's alert firing on the Grafana dashboard before the failure.
- Labeled dataset with a dataset report; time-based train/val/test splits with gaps; a held-out
  set of unseen fault types.
- Baselines (thresholds, Isolation Forest, LSTM, GRU) and the pre-trained + fine-tuned
  Transformer, with ablations (no pre-training, no call-graph attention), all evaluated on the
  same splits.
- Live FastAPI inference service reading from Kafka, with /health, /predict and /metrics;
  latency measured.
- Unit tests, GitHub Actions CI passing, pinned dependencies, no secrets in the repo.
- README.md: problem in one paragraph, Mermaid architecture diagram, quickstart, results table,
  limitations, future work. RESULTS.md with real numbers and plots. docs/INTERVIEW_NOTES.md
  explaining every design choice in simple language so I can defend it in interviews.
- 4 resume bullets in RESULTS.md using ONLY measured numbers.

### Non-negotiable rules
- Never invent numbers, results or citations. If the Transformer loses to a baseline, report
  it honestly and explain why.
- Mitigation actions are shown as suggestions only; don't claim they prevent failures unless
  tested.
- Keep code simple and readable; explain each new concept to me in 2–3 plain sentences in
  INTERVIEW_NOTES.md.

### How to work (summary)
- Execute PLAN.md top to bottom: implement → run → verify the "done when" test → tick →
  update STATUS → commit.
- Verify for real; never mark something done because the code "should" work.
- After 3 failed approaches on one problem, take the simplest working alternative and record
  why in docs/DECISIONS.md.
- Long jobs: a SHORT run first (15–30 min of data, 1–2 epochs), then the full run in the
  background with logs in logs/.
- Only stop to ask for admin rights, manual installs, passwords, or money/cloud resources.
- Defaults: Online Boutique on kind. Size everything to the machine.

### Follow-up requirements (owner, 2026-12-15)
- Failure onset label = threshold on **frontend p99 latency or error rate**. Onset must come
  after the fault starts; report the lead-time window that is actually available.
- Missing trace coverage must be explained. Uninstrumented services stay in the call graph as
  nodes inferred from client-side spans.
