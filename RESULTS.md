# TraceGuard results

Every number here is copied from a file in `results/` that a script wrote:

- model metrics: `results/full/results_table.md` (from `python -m traceguard.results --run full`, built from `results/full/*_s*.json`)
- dataset: `results/full/dataset_report.md` and `dataset_stats.json`
- serving latency: `results/latency.json` (from `scripts/measure_latency.py`)
- demo: `results/demo/*.json` (from `make demo`)
- the superseded first protocol, kept for comparison: `results/full-v1/results_table.md`

Mean ± std is over 3 seeds. The two rules are deterministic, so they have one run.

## Setup in one paragraph

Online Boutique runs on a local kind cluster under synthetic load (10 instrumented services).
Spans go from the OpenTelemetry Collector to Kafka and are aggregated into 10 s per-service
windows (12 features per service). Chaos Mesh injected **51 ramping fault episodes over 8.02 h**:
- 5 fault types: network delay, CPU stress, pod failure, packet loss, memory stress.
- The frontend p99 breached the SLO (1200 ms, or 5% errors, or a traffic collapse) in **40 incidents**.

Task: from the last 180 s of traces, predict whether the frontend breaches the SLO within the next 60 s.

Splits are by time, with 240 s gaps between them:
- train: 3.9 h
- val: 1.5 h
- test: 2.4 h

Packet loss and memory stress appear only after 70% of the run, in a separate **unseen-fault test set**.

## Protocol

All models are scored on the same windows.

1. **Cross-validation inside train+val.** Forward-chaining cross-validation (3 folds, each
   trained on earlier data only) chooses the number of epochs for the neural models.
2. **Threshold.** Each model's alert threshold is the max-F1 point on the out-of-fold
   predictions, then frozen.
3. **Final fit and test.** The final model is refit on all of train+val, then scored once on test.

Nothing was tuned on test numbers. A short smoke run was used only to check that the code ran.

## Main result: test period, seen fault types

24 positive windows, 4 SLO incidents, 0.66 monitored hours.

| model | AUPRC | AUROC | F1 | incidents warned | median lead (s) | false alarms / h |
|---|---|---|---|---|---|---|
| Static SLO-proximity rule | 0.349 | 0.727 | 0.426 | 100% | 35 | 13.6 |
| Static z-score rule | 0.243 | 0.707 | 0.328 | 50% | 60 | 16.6 |
| Isolation Forest | 0.434 ± 0.021 | 0.787 ± 0.005 | 0.447 ± 0.018 | 75% ± 0% | 60 ± 0 | 16.6 ± 1.2 |
| LSTM | 0.429 ± 0.040 | 0.758 ± 0.011 | 0.231 ± 0.131 | 33% ± 12% | 27 ± 12 | 2.0 ± 1.9 |
| GRU | 0.337 ± 0.079 | 0.704 ± 0.034 | 0.131 ± 0.133 | 25% ± 20% | 22 ± 12 | 1.0 ± 1.4 |
| **Transformer (pre-trained + fine-tuned)** | **0.569 ± 0.058** | 0.777 ± 0.081 | **0.540 ± 0.071** | 67% ± 12% | 60 ± 0 | 6.5 ± 1.9 |
| ablation: no pre-training | 0.579 ± 0.039 | 0.799 ± 0.036 | 0.485 ± 0.118 | 67% ± 12% | 57 ± 5 | 11.5 ± 9.1 |
| ablation: no call-graph attention | 0.488 ± 0.056 | 0.739 ± 0.072 | 0.352 ± 0.079 | 50% ± 0% | 43 ± 6 | 5.5 ± 7.8 |

The base rate (the AUPRC of a random scorer) is 0.100. The 60 s lead time is the cap set by the prediction horizon.

![AUPRC per model](docs/figures/full_pr_auc.png)
![PR curves](docs/figures/full_pr_curves.png)
![Test timeline](docs/figures/full_test_timeline.png)

### Other measured outputs

These are from the same table, test period, seen fault types.

| model | time-to-failure MAE (s) | naive TTF MAE (s) | root-cause accuracy (n) | inference p50 / p95 (ms) | train time (s) | params |
|---|---|---|---|---|---|---|
| Isolation Forest | - | - | 33% (3) | 37.33 / 60.30 | 4.1 | - |
| LSTM | - | - | 0% (1) | 0.76 / 2.42 | 56.2 | 41089 |
| GRU | - | - | 0% (0) | 1.51 / 2.88 | 89.4 | 32769 |
| Transformer | 52 ± 3 | 74 | 22% ± 16% (3) | 2.76 / 5.81 | 1053.1 | 31694 |

Notes on the columns:
- Train time includes the cross-validation fits and, for the Transformer, pre-training, on 8 CPU threads.
- Root-cause accuracy asks whether the "suspected service" at the first alert is the injected
  target. Chance is 10%, but n = 3 incidents is far too few to support a claim.

## Unseen fault types (packet loss, memory stress)

35 positive windows, 8 incidents. The base rate is 0.078.

| model | AUPRC | AUROC | F1 | incidents warned | false alarms / h |
|---|---|---|---|---|---|
| Static SLO-proximity rule | 0.153 | 0.558 | 0.189 | 38% | 8.8 |
| Isolation Forest | 0.143 ± 0.005 | 0.587 ± 0.004 | 0.166 ± 0.014 | 38% ± 0% | 9.8 ± 1.9 |
| LSTM | 0.131 ± 0.032 | 0.553 ± 0.023 | 0.000 | 0% | 0.0 |
| GRU | 0.090 ± 0.021 | 0.491 ± 0.062 | 0.000 | 0% | 0.0 |
| Transformer | 0.197 ± 0.051 | 0.628 ± 0.040 | 0.054 ± 0.044 | 8% ± 6% | 0.3 ± 0.4 |
| ablation: no pre-training | 0.137 ± 0.038 | 0.562 ± 0.049 | 0.063 ± 0.055 | 17% ± 16% | 12.0 ± 16.4 |
| ablation: no call-graph attention | 0.092 ± 0.034 | 0.472 ± 0.048 | 0.000 | 0% | 5.9 ± 8.3 |

**This is a failure, and it should be read as one.** No model generalises well to fault types it
has never seen:
- The Transformer has the best ranking (AUPRC 0.197, about 2.5× the base rate), but at its frozen
  threshold it warns before only 8% of these incidents.
- The simple SLO-proximity rule warns before 38%, because it does not depend on learned patterns.
- The Transformer's time-to-failure error is worse than the naive baseline here: 88 ± 10 s
  against 70 s.

## Serving

Measured against the live Docker container on this laptop (`results/latency.json`, n = 300 after
a 20-request warm-up, client on the same machine):

| path | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|
| model inference inside the container | 3.77 | 9.26 | 21.60 |
| `POST /predict` round trip (18 windows × 10 services × 12 features as JSON) | 54.36 | 62.84 | 75.21 |
| `GET /predict` (latest live prediction, what the dashboards poll) | 3.22 | 5.65 | 7.46 |

Most of the POST time is JSON encoding and Docker Desktop's network path on Windows, not the model.

## Live demo

`make demo` injects a ramping network delay into productcatalogservice (a fault type seen in
training) while the deployed model scores live traffic. These are six real runs
(`results/demo/20261217-*.json`):
- Run 3 was made from a fresh `git clone` after `make up`.
- Runs 4–6 were made while checking phases 8–10 (alert policy, incident agent, workflows), with
  the same model bundle.

| run | first SLO incident (window) | sustained alert lead | confident alert lead (p ≥ 0.5) | first single breaching window |
|---|---|---|---|---|
| 1 | 1797446130 | 120 s | 60 s | 1797446130 |
| 2 | 1797446700 | 90 s | 80 s | 1797446680 |
| 3 (clean clone) | 1797447720 | 120 s | 80 s | 1797447510 |
| 4 | 1797493490 | 100 s | 70 s | 1797493460 |
| 5 (agent) | 1797495430 | 110 s | 70 s | 1797495390 |
| 6 (agent + workflows) | 1797496220 | 100 s | 60 s | 1797496220 |

How to read the columns:
- **SLO incident** uses the same definition as the dataset: at least 2 consecutive breaching windows.
- **Sustained** means the alert stayed on without a gap until the incident.
- **First single breaching window** is listed for transparency. In runs 2–5, the first breach
  was a lone 10 s p99 blip with normal windows on both sides.
  - In run 3, that blip happened 5 s after the fault started, while the first ramp stage was still tiny.
  - Under a single-window definition, run 3 has **no** early warning and run 2's lead is 70 s / 60 s.

How the demo script got here:
1. The first version counted a one-window flicker and a window from before the fault was applied,
   and reported a 210 s lead for run 1. That was wrong and was fixed.
2. The single-window breach rule was then replaced by the dataset's incident rule, after run 3.
3. All three summaries were recomputed from their unchanged timelines with
   `traceguard.demo.summarize`.

Six runs of one familiar fault type are a demonstration, not a measurement: the test-set table
above is the measurement.

## Evaluation report (`make eval`)

`make eval` writes `results/eval/report.md` and `report.json`. It recomputes or reads every
number below from `results/` and `data/full`. Without `data/full` (a fresh clone), the parts that
need it are marked skipped; root-cause numbers are then read from the committed rule comparison.

### Early warning per incident

Each incident's warning time is recomputed from the saved test scores with each model's own
threshold. The script checks that its counts match the recorded results for every seed.
Incidents are pooled over 3 seeds (the rules have one).

| model | split (incidents, pooled) | missed | 10–20 s | 30–40 s | 50–60 s | median lead when warned |
|---|---|---|---|---|---|---|
| Static SLO rule | test (4) | 0 | 1 | 2 | 1 | 35 s |
| Isolation Forest | test (12) | 3 | 0 | 2 | 7 | 60 s |
| Transformer | test (12) | 4 | 1 | 0 | 7 | 60 s |
| Static SLO rule | unseen (8) | 5 | 1 | 0 | 2 | 50 s |
| Isolation Forest | unseen (24) | 15 | 9 | 0 | 0 | 20 s |
| Transformer | unseen (24) | 22 | 2 | 0 | 0 | 15 s |

When the Transformer warns on a familiar fault, it usually warns at the edge of the 60 s
horizon. On unseen fault types it rarely warns at all. The full table, with LSTM, GRU and the
z-score rule, is in the report.

### Root cause: is the injected service ranked first?

For every SLO incident caused by a logged fault, services are ranked on the last window before
the breach and compared with the fault log's target. Three rules were compared. The rule was
chosen on dev incidents (train + val periods) only, and chance top-1 is 10%. The z-score variant
with an "abnormal callee" adjustment scored exactly the same as plain z-scores on every split.

| rule | dev top-1 / top-3 (24) | test top-1 / top-3 (4) | unseen top-1 / top-3 (9) |
|---|---|---|---|
| z-score (most abnormal service) | 0.125 / 0.417 | 0.250 / 0.500 | 0.111 / 0.444 |
| **call-path (chosen)** | **0.375 / 0.542** | 0.500 / 0.500 | 0.111 / 0.444 |

The call-path rule puts a common slow caller first. Otherwise it follows elevated latency down
the call graph to the deepest elevated service. It helps on familiar faults and does not help
on unseen ones.

### Incident agent (2 live incidents, deterministic planner)

No LLM key is configured, so only the deterministic planner ran live. The LLM planner is
covered by tests with a mocked client and has no measured numbers.

| incident (demo run) | tool calls | statements kept / removed | alert window → brief | incident opened → brief | root cause named | injected |
|---|---|---|---|---|---|---|
| inc-1797495320 (5) | 10 | 8 / 0 | 35.9 s | 5.8 s | productcatalogservice | productcatalogservice |
| inc-1797496120 (6) | 11 | 8 / 0 | 38.4 s | 7.7 s | recommendationservice (miss) | productcatalogservice |

How to read the table:
- **Statements** are the summary, the root-cause claims, the actions and the customer estimate.
  Each one is checked against evidence gathered in the same incident.
- **Alert window → brief** includes the alert policy's consecutive windows before an incident opens.
- **Approvals.** Each brief asked for one scale approval. It was never approved, so nothing was
  executed.

In run 6, productcatalogservice's own latency z-score was 1.95. That is just under the 2.0 at
which the rule follows the blame to a callee, so the rule stopped at its caller.

### RefundGuard (synthetic claims)

These numbers come from 1,200 synthetic test claims (`results/refundguard/report.json`). They
show how the method behaves under the simulator's assumptions, not accuracy on real customers.

| test metric | video signals only | all signals |
|---|---|---|
| AUROC | 0.779 | 0.902 |
| flagged precision | 0.346 | 0.473 |
| flagged recall | 0.578 | 0.807 |
| honest claims flagged (friction) | 10.9% | 9.0% |
| honest claims sent to a person | 3.3% | 3.6% |
| fraudulent claims approved | 42.2% | 19.3% |

There is no reject decision: the strictest outcome is a person's review.

## Before and after the training fix

The first training protocol (`results/full-v1/`) had a real flaw:
- It early-stopped on a single validation split that held only a few incidents, with a 3.1% positive rate.
- So the neural models were effectively kept at their first epoch.

Protocol v2 (cross-validated epochs and thresholds, signal-free labels dropped from the training
loss, light augmentation) was designed without looking at test numbers. Seen-fault test results:

| model | AUPRC v1 → v2 | F1 v1 → v2 | false alarms / h v1 → v2 |
|---|---|---|---|
| Transformer | 0.480 → 0.569 | 0.447 → 0.540 | 10.0 → 6.5 |
| no pre-training | 0.385 → 0.579 | 0.341 → 0.485 | see tables |
| no call-graph attention | 0.452 → 0.488 | 0.375 → 0.352 | see tables |
| LSTM | 0.371 → 0.429 | 0.418 → 0.231 | 9.0 → 2.0 |
| GRU | 0.324 → 0.337 | 0.306 → 0.131 | 15.6 → 1.0 |

Not everything improved:
- The Transformer's AUROC fell from 0.806 to 0.777.
- LSTM and GRU rank better (higher AUPRC), but their cross-validated thresholds are conservative
  on the test period, so their F1 and incident recall dropped.

Picking thresholds on test would hide this, so they were left as chosen.

## Honest reading

1. **The call-graph Transformer is the best model on seen fault types.** Its AUPRC is 0.569 against
   0.434 for the best classical baseline (Isolation Forest) and 0.349 for a static SLO rule, with
   the best F1 (0.540) and fewer false alarms than every baseline that warns as often.
2. **Pre-training did not measurably help on seen faults.** The no-pre-training ablation scored
   0.579 ± 0.039 against 0.569 ± 0.058, a statistical tie. It may help a little on unseen faults
   (0.197 vs 0.137 AUPRC), but with 8 incidents and 3 seeds that is a hint, not a result.
   - Why: masked reconstruction on 5.4 h (train+val) of mostly normal traffic teaches the model what normal
     looks like. The supervised task has enough labels (127 positive windows) to learn that too.
3. **Call-graph attention helped.** Removing it dropped AUPRC on both test sets (0.569 → 0.488 seen,
   0.197 → 0.092 unseen). On the seen set the gap is about 1.4 seed standard deviations: consistent,
   but not conclusive.
4. **Some failures cannot be predicted from traces.**
   - Pod failure reaches the first breach in a median of 6 s (dataset report), so there is no
     precursor to see.
   - Memory pressure is invisible in latency until the process is killed.
   - Both need metrics (memory, restarts), not only traces.
5. **The test set is small.** There are 4 incidents in the seen-fault test period and 8 in the
   unseen one.
   - Incident-level numbers move in 25% / 12.5% steps.
   - The false-alarm rate is measured over only 0.66 h.
   - Treat differences smaller than about one standard deviation as noise.
6. **Root cause is the weaker half.** The chosen ranking rule names the injected service first
   in 37.5% of dev incidents (chance 10%), 2 of 4 test incidents and only 1 of 9 unseen-fault
   incidents. The agent's live briefs inherit that: 1 correct and 1 miss in 2 runs.
7. **The agent and RefundGuard are demonstrations.** The agent was measured on 2 live incidents
   with its deterministic planner. RefundGuard was measured on synthetic claims only.
8. **Scope.** This is one demo app on one laptop under synthetic load. The model (31,694 parameters)
   learns this system's patterns. It is not a general-purpose failure predictor and would need
   retraining for another system.

Mitigations shown on the dashboards are **suggestions only**. They are heuristics for a human,
are never executed automatically, and were never tested to prevent failures.

## Resume bullets (measured numbers only)

- Built an end-to-end microservice failure-prediction pipeline (kind + Online Boutique →
  OpenTelemetry → Kafka → 10 s trace windows). Collected 8.0 h of traces with 51 Chaos Mesh fault
  episodes and 40 labelled SLO incidents, using time-based splits and a held-out set of unseen fault types.
- Designed a call-graph-masked Transformer (31.7k parameters, masked-reconstruction pre-training)
  that reached test AUPRC 0.569 ± 0.058 vs 0.434 for Isolation Forest and 0.349 for a static SLO rule
  (3 seeds). It warned before 67% of incidents with a 60 s median lead, and ablations quantified the
  value of call-graph attention.
- Found and fixed a training-protocol flaw (early stopping on a tiny validation split kept models
  at their first epoch) with forward-chaining cross-validation. Transformer test AUPRC went from
  0.480 to 0.569 and false alarms from 10.0 to 6.5 per hour, without tuning on test data.
- Served the model live with FastAPI reading Kafka (3.8 ms p50 model inference, 3.2 ms p50 for the
  latest prediction), with Prometheus/Grafana and a React dashboard. In 6 live fault-injection demos the
  alert held 90–120 s before the SLO incident, and a train/serve skew test checks that live and
  offline scores agree within 1e-4.
