# TraceGuard: interview notes

Plain-language explanations of every design choice, so you can defend them. Each concept gets
2–3 sentences. Numbers are in RESULTS.md (all measured, none invented).

---

## 1. The problem in one breath
Microservice apps fail in ways that spread: one slow service makes its callers slow, and the
user sees a broken page. Most alerting fires *after* the user-facing SLO is already broken.
TraceGuard reads distributed traces and tries to predict an SLO breach about a minute *before*
it happens, so an engineer gets a head start.

## 2. Platform

**Online Boutique.** Google's open-source demo shop: 11 microservices in Go, Python, Node.js,
Java and C#, talking over gRPC. It is the standard "realistic but runnable on a laptop" app,
and its built-in load generator simulates shoppers.

**kind (Kubernetes in Docker).** Runs a real Kubernetes cluster inside one Docker container.
It gives real pods, services, restarts and probes, so faults behave like production, and it
needs no cloud account.

**Why kind for the app but Docker Compose for Kafka/Jaeger/Grafana?** The app and the faults
need Kubernetes. The data plane doesn't. Compose keeps the cluster small enough for a 16 GB
Docker limit, and the data plane can restart without touching the app. Both share the `kind`
Docker network, so pods reach `kafka:9092` by name.

**Distributed trace / span.** A trace is the full story of one user request. Each step (the
frontend handling a page, the frontend calling the cart service) is a *span* with a start
time, a duration, a status and a parent. Spans let you see *where* time and errors come from.

**OpenTelemetry (OTel) and the Collector.** OTel is the vendor-neutral standard for emitting
traces. Services send spans to the OTel Collector, which batches them and fans them out to
Jaeger (for humans) and Kafka (for the model). Decoupling the producers from the consumers
means the model never slows down the app.

**Kafka.** A durable, ordered log of messages. The collector writes span batches to topic
`otlp_spans`. The training-data consumer and the live inference service read it
independently, each with its own consumer group, so they don't interfere.

**Jaeger.** A trace viewer. It isn't needed by the model, but it is how you debug and how you
show an interviewer what a trace looks like.

## 3. Trace coverage (a good interview story)
Only 7 of the 10 app services emit their own spans. In the v0.10.7 source, shipping (Go) and
ad (Java) have `TODO` stubs where tracing should be, and cart (C#) has none. Instead of
pretending, TraceGuard uses **client-side spans**: when the frontend calls `CartService/GetCart`,
the frontend's own span records how long the call took and whether it failed. So every service
is still a node in the call graph, observed by its callers. The Java agent could add adservice
server spans without code changes. cart (trimmed single-file .NET) and shipping (Go) would need
image rebuilds or code changes.

## 4. Features

**10-second windows.** Spans are bucketed by end time into 10 s windows. For each service:
request count, error rate, p50/p95/p99 latency of its own server spans (`srv_*`). For calls
*into* it seen by callers: count, error rate, p50, p95 (`in_*`). For calls it makes:
count, error rate, p95 (`out_*`). That gives a tensor `X[time, service, feature]`.

**Percentiles (p95/p99).** p99 = the latency 99% of requests beat. Averages hide the slow tail
that users actually notice. p99 is the classic SLO metric.

**Why empty windows still matter.** If the frontend dies, there are *no* spans. The aggregator
emits every window anyway, with count 0, because silence is a failure signal, not missing data.
Windows where the *collector* was down are marked "not present" and never used.

**log1p + robust scaling.** Latencies and counts are heavy-tailed (100 ms normally, 30 s in an
incident), so they go through `log(1+x)`. Each (service, feature) is then centered on the
training median and divided by the IQR, which outliers can't distort the way they distort mean/std.

## 5. Labels: what "failure" means

**SLO (Service Level Objective).** A promise about user experience, e.g. "p99 latency under
600 ms". TraceGuard defines failure on the *frontend* only, because that is what users see:
p99 above the SLO, error rate above 5%, or traffic collapse. A breach must last 2 or more
windows (20 s) to count as an incident, which filters one-off blips.

**Where the thresholds come from.** They are fitted on fault-free windows of the training
period only: max(3× median, 1.5× the 99.9th percentile), so normal noise almost never counts as
failure. Fitting them on test data would be leakage.

**Prediction target.** `y[t] = 1` if an incident is ongoing at any point in the next H windows
(H = 6, i.e. 60 s). Windows where the system is *already* failing are excluded: flagging those
is detection, not prediction, and including them would inflate every score.

**Why faults ramp.** Real incidents often build up (a slowly saturating dependency, growing
packet loss). Each fault steps up in severity, e.g. network delay 5 → 320 ms, which creates a
precursor phase the model can learn from. About a third of episodes stop the ramp early and
may never break the SLO, so the model must learn "will this break?", not "is there a fault?".

**Abrupt faults are kept on purpose.** pod-failure and mem-stress (OOM kill) give little or no
warning. They show where prediction is impossible, which is an honest limitation.

## 6. Splits

**Time-based splits.** Train on the past, validate on the next period, test on the last. A
random split would put almost identical neighbouring windows in train and test (leakage) and
give an unrealistically high score.

**Gaps.** Between splits there is a gap of lookback + horizon windows (4 min). Without it, the
last training sample's *label* would look into the first validation window's *input*.

**Unseen fault types.** net-loss and mem-stress are only injected in the last 30% of the run
(the test period) and never in train/val. `test_unseen` measures generalization to failure
modes the model never saw, which is the real-world case.

## 7. Models

**Static rules.** (a) SLO proximity: how close the frontend is to its SLO right now; (b) max
z-score: the largest normalized latency/error value of any service. These are what most teams
run today, so they are the bar to beat.

**Isolation Forest.** An unsupervised anomaly detector: it builds random trees and measures how
quickly a point gets isolated. Anomalies isolate fast. It is trained only on normal windows,
so it needs no labels, but it flags *any* unusual behaviour, not specifically "about to fail".

**LSTM / GRU.** Recurrent networks that read the last 3 minutes window by window and keep a
memory. GRU is a lighter LSTM. These are the standard deep-learning baselines for
time-series classification.

**Call-graph Transformer (the TraceGuard model).** Each (time, service) cell is a token. Two
kinds of attention alternate:
- *Spatial attention* across services at each time step, **masked by the call graph**: a
  service can only look at itself, its callers and its callees. Failures propagate along calls,
  so this bakes in the structure instead of forcing the model to discover it from little data.
- *Temporal attention* across the 18 time steps of each service, which captures trends such as
  "latency has been rising for 2 minutes".

**Attention (one line).** Each token computes how relevant every other allowed token is and
takes a weighted average of their information. The mask sets which tokens are "allowed".

**Self-supervised pre-training (masked reconstruction).** 30% of the (time, service) tokens are
hidden, and the encoder must predict their features from the rest. It needs no labels, so the
model learns what normal service interactions look like from all the training traffic before
it sees the few labelled failures.

**Fine-tuning.** The same encoder plus a small classification head is then trained on the
labels with class-balanced binary cross-entropy. The epoch with the best validation PR-AUC is
kept (early stopping).

**Ablations.** *No pre-training*: same model, random start, which tells you if pre-training
helps. *No call-graph attention*: every service attends to every other, which tells you if the
graph structure helps. Ablations turn "my model is good" into "this specific idea is
responsible for X".

## 8. Evaluation

**PR-AUC.** The area under the precision-recall curve. With rare positives it is far more
honest than accuracy (always predicting "fine" would be 90%+ accurate) and stricter than ROC-AUC.

**Threshold chosen on validation.** Each model's alert threshold maximizes F1 on validation,
then is frozen for test. Picking it on test would be cheating.

**Incident-level metrics.** What operators care about: of the real incidents, what fraction got
an alert *before* they started (incident recall), how early (lead time), and how many alerts
were false per hour. A false alarm = an alert onset with no incident in the next 60 s.

**Seeds.** Neural models run with several random seeds and report mean ± std, so a lucky seed
can't masquerade as a better model.

## 9. Serving

**FastAPI service.** A background thread consumes Kafka, rebuilds the same 10 s windows with the
*same code* used for training (no train/serve skew), keeps the last 18 windows in a ring buffer
and scores each new window. `/health` reports readiness, `/predict` returns the latest
prediction (GET) or scores a block you send (POST), and `/metrics` exposes Prometheus metrics.

**Prometheus + Grafana.** Prometheus scrapes `/metrics` every 5 s and Grafana graphs it. The
key panel overlays "TraceGuard alert" and "actual SLO breach" as step lines: the gap between
them is the warning time.

**Mitigation suggestions.** When alerting, the service names the most abnormal service and a
first action (e.g. "check CPU/network; consider scaling out productcatalogservice"). These are
*suggestions for a human*. They are not automated and have not been tested to prevent failures.

**Model bundle.** Weights, call graph, scaler, threshold and SLO are saved together in one file.
The inference container loads exactly what training produced, so nothing is configured twice.

## 10. Engineering

**Pinned dependencies.** `requirements.lock` pins every package version (torch CPU wheel
included), so a clean clone installs the same environment. CI uses the same lock.

**CI.** GitHub Actions runs ruff, the unit tests and a gitleaks secret scan, and checks that the
manifests render. Nothing in CI needs a cluster, so it is fast and deterministic.

**Fault injection with Chaos Mesh.** A Kubernetes-native chaos tool: you apply a custom resource
(`NetworkChaos`, `StressChaos`, `PodChaos`) and its daemon applies `tc` netem rules or stress
processes inside the target pods. Every stage is logged with timestamps as ground truth.

**Static web dashboard with recorded data.** Vercel serves static files; it cannot reach Kafka on
a laptop. So a script exports the real result files into JSON, and the React app only draws what
is in that JSON, each file tagged with its source run. Live mode is a separate tab that polls the
API directly when one is reachable.

**Laptop sleep is a data-quality bug.** When the machine sleeps, the cluster sleeps too, and the
empty windows would look exactly like a traffic outage. Recorded suspend periods are therefore
masked as missing data before labelling, so a sleep can never become a fake incident.

**Forward-chaining cross-validation.** For time series you cannot shuffle: a model must never
train on the future. So the training period is cut into time blocks, and each fold trains on the
blocks before a validation block (with a gap). Averaging over several folds gives a much steadier
signal than one small validation split, which is how the number of epochs and the alert
threshold are picked.

**Signal-free labels.** If a pod is killed at 12:00:05, the window at 11:59:50 is labelled "will
fail within 60 s", but nothing in its traces can know that. Training on such windows only teaches
noise, so they are left out of the training loss. They are still counted in evaluation, so the
reported numbers stay honest.

**Train/serve skew test.** Features computed offline (dataset) and online (live API) come from
different code paths. An integration test feeds the same windows through both and checks the
model gives the same probability, so the deployed model sees exactly what it was trained on.

**Risk as a multiple of the threshold.** The alert threshold is learned (from cross-validation),
so it can be 0.006 or 0.4 depending on the model. Showing "probability ÷ threshold" means 1.0
always means "alerting", whichever model is deployed, so dashboard colours never lie.

**Three ways to measure a demo's warning time.** The first alert can be a one-window flicker,
so it flatters the model. The sustained alert (it stays on until the failure) is what a pager
rule with a short hold-down would see, and the confident alert (p ≥ 0.5) is the most
conservative. Reporting all three stops one lucky window from becoming the headline.

**Latency: model time vs round trip.** Inside the container the model takes a few
milliseconds; a full POST with 18×10×12 numbers as JSON takes ~50 ms, mostly encoding and
Docker Desktop networking. Dashboards read the latest cached prediction with a cheap GET, so
the model runs once per 10 s window, not once per viewer.

**Hysteresis and de-duplication.** A raw threshold flickers around the line and would page
someone several times for one failure. The alert policy opens an incident when risk crosses
1× the threshold but only closes it after three windows below 0.5×; crossings in between belong
to the same incident id, so one failure means one alert.

**Circuit breaker.** When a dependency (Kafka, Prometheus, Jaeger, kubectl) keeps failing, we
stop calling it for a while and fail fast instead of piling up slow timeouts. After the pause,
one trial call is allowed; if it works the breaker closes again. Retries use exponential
backoff with jitter so many clients don't retry in lock-step.

**Fallback detector.** If the model file is missing or broken, or inference throws, the API
keeps working with the static SLO-proximity rule and marks every output and alert
`mode=fallback`. A degraded answer that says it is degraded beats no answer.

**Liveness vs readiness.** `/healthz` only says the process is alive (restart it if not).
`/readyz` says whether it can do its job right now (a scorer is loaded and Kafka is connected);
an orchestrator stops sending traffic to it until it is ready, without restarting it.
