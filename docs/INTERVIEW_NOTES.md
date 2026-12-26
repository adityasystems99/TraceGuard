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

**Loopback-only ports.** Publishing a container port as `8000:8000` listens on every network
interface, so anyone on the same Wi-Fi can reach it. Kafka has no login and Grafana keeps its
default admin account, so that is a real risk. Writing `127.0.0.1:8000:8000` limits it to this
machine, and containers still talk to each other over the private Docker network. Each port is
bound twice, on `127.0.0.1` and `[::1]`, because Windows resolves `localhost` to IPv6 first. A
refused IPv6 attempt makes Windows wait before trying IPv4, which would slow every client.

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

**Production Helm values and Kubernetes Secrets.** The chart stores only Secret names and key
references in values; Kubernetes injects secret bytes at runtime, so credentials do not enter
the release configuration. Production rendering rejects marked placeholders, and the incident
agent's action RBAC stays disabled until a human-approved operational workflow is reviewed.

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

**A control room that never guesses.** The opening page separates "no data" from "all good":
when the API is unreachable, warming up or stale, the risk and indicators show N/A and the page
says why, instead of a calm green. An alert counts as "preceded the breach" only when an SLO
incident (2+ breaching windows) starts after the alert and within the model's 60 s horizon, and
mitigations are labelled advisory.

**Decoration that costs almost nothing.** The green "river" behind the control room is static
SVG that only moves with CSS `transform` and `opacity`. The browser can animate those on the
GPU compositor without re-running layout or paint. It ignores clicks, stops under
`prefers-reduced-motion` and is hidden when printing.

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

**Call-path root cause.** The frontend gets slow whenever anything below it is slow, and a
service that waits on a slow callee looks slow too. So instead of blaming the most abnormal
service, the rule follows the call graph down to the deepest service that still looks
elevated; and when several callees of one caller all look slow *from the caller's side* while
their own spans look normal, the caller (or its network) is blamed. The rule was picked by its
accuracy on the training period only, never on the test period.

**Evidence verifier ("no evidence, no claim").** Every sentence in an incident brief must list
evidence ids (a trace id, a PromQL query, a log line hash, a deploy name) that a tool returned
during this same incident. A checker deletes every claim whose ids were never returned, and
the brief lists what was deleted and why. This makes made-up statements visible and removable
instead of trusting the writer, human or LLM.

**Approval gating.** The agent can only *ask* for a reversible action such as scaling or a
rollback; that creates a "pending" row. A person approves or rejects it, and only then does
the action run, exactly once: a database update that only succeeds on an "approved" row makes
a double click or a retried request harmless. Destructive actions do not exist as tools.

**Audit log.** Every step of an investigation (the prompt, the model's answer, each tool call
and result, the verifier's deletions, approvals) is written to one table with the incident
id. Afterwards anyone can replay exactly what the agent saw and did, which is what a
postmortem or a security review needs.

**Deterministic fallback planner.** Without an LLM key, or when the LLM refuses, answers
badly twice or runs over its budget, a fixed sequence of tool calls plus plain rules writes the
brief. It is less flexible but predictable, and the brief says which planner wrote it, so
rule output is never passed off as an LLM's.

**Record and replay tests.** We ran one real investigation against the live cluster and saved
every response the tools got. Tests answer from that file, so they exercise the real response
shapes without a cluster, and any request that was not recorded fails loudly instead of
quietly calling a real service.

**Rate-limited customer notices.** One incident can touch several groups of shoppers, so a
notice is written per segment ("shoppers checking out"), not per service. Each segment gets at
most one notice per 30 minutes, so a flapping alert cannot spam the status page. Notices never
name a cause or promise a fix, because at that moment nobody knows either.

**Reminders and escalation.** Every task gets a due time from the severity (15 minutes for SEV1,
1 hour for SEV2, 4 hours for SEV3). Half-way through, the owning team is reminded; when the
task is overdue it is escalated to the incident commander, once. The check runs on a timer and
is safe to repeat, because it records when it reminded or escalated.

**Postmortem from the audit log.** The postmortem is assembled only from what was recorded:
the brief's claims with their evidence ids and a timeline in which every line points at an
audit-log row. Nothing is written from memory, so it cannot contain a step that did not happen.

**MCP (Model Context Protocol).** A standard way for AI tools (Claude Code, Claude Desktop,
IDEs) to discover and call another program's functions. TraceGuard's MCP server exposes five
read-only tools (risk, suspects, briefs, incidents, open tasks), so an engineer can ask their
assistant about an incident without copying data around, and nothing it exposes can change
the system.

**RefundGuard: no reject path.** A refund claim can only be approved, sent back for a live
recording, or given to a person. "Reject" is not a value the code can produce, and a fuzz
test throws thousands of random and extreme claims at it to check that. A wrong rejection
accuses an honest customer, so that call stays with a human.

**Missing evidence is not evidence.** Many phones write no provenance data, and detectors are
not always run. A statistically optimal model would still rank such claims above honest claims
that were cleared by their evidence. We chose a policy instead: an unknown signal is scored as
a typical honest value. It costs some fraud recall, and the evaluation reports how much.

**Synthetic evaluation.** There is no real claims data, so RefundGuard is evaluated on a
simulator whose assumptions are written down (fraud rate, fraud kinds, missing rates). Those
numbers show that the method behaves as designed and how much each signal group adds under
those assumptions. They say nothing about accuracy on real customers.

**Lead-time buckets.** A median lead hides how warnings are spread: "60 s median" could mean
every incident got a minute, or half got a minute and half got nothing. `make eval` lists each
incident's warning time in buckets (missed, 10–20 s, 30–40 s, 50–60 s), so the misses stay
visible next to the hits.

**An evaluation that checks itself.** The report recomputes each incident's lead from the
saved scores rather than trusting a summary. It stops with an error if its warned count differs
from the count recorded at training time. A silent mismatch would mean the report and the
results table describe different things.

**Skipped, not filled in.** The large dataset is not in git, so a fresh clone cannot recompute
everything. Those parts of the report say "skipped" and name the command that rebuilds them.
Root-cause numbers fall back to the committed result file, and the report says where each
number came from.

## Local Kubernetes deployment (2026-12-21)

**Static JWKS as a stand-in identity provider.** OIDC means a token is a JWT signed by the
identity provider, and a service checks the signature with the provider's public keys (its JWKS).
Locally we generate our own key pair, hand the public half to the services as a JWKS file and sign
test tokens with the private half. The checks (signature, expiry, issuer, audience, roles) are the
production code; only the key source differs (a file instead of the provider's JWKS URL), so
discovery and key fetching are not exercised locally.

**Why a deployment finds bugs that `helm lint` cannot.** Lint and render checks only prove the
YAML is well formed. Running it showed that Helm turns `1000000` into `1e+06` (YAML numbers are
floats) and that the web image only reads its nginx config from a rendered template path, so the
chart's proxy config was silently ignored. Both are now guarded by CI checks.

**Ready is not the same as working.** `/readyz` can be green while no data flows. We also sent
synthetic spans through collector, Kafka, predictor, risk topic, API, alert topic, agent and
PostgreSQL, and checked each hop. Synthetic traffic proves the plumbing, never model quality.

**Topics before consumers.** A Kafka consumer with `auto.offset.reset=latest` that subscribes to a
topic before it exists starts at the end of the log once the topic appears, so the first message
is skipped. Production topics are created in advance (the spans topic with one partition).

**A preflight gate proves preconditions, not health.** The readiness script checks that the
target is the cluster a human confirmed, that the values render with every production guard, and
that the named Secrets and images exist. It cannot show the release works: that takes a rollout
and smoke tests against the real dependencies, which is why "gate passed" and "production-ready"
are different statuses.

**Content-Security-Policy (CSP).** A response header that tells the browser which sources a page
may load scripts, styles, fonts and connections from. With `script-src 'self'` an injected
`<script>` or a compromised CDN cannot run code, which is why the opening page moved its scripts
into files on the same origin instead of loosening the policy.

**Subresource Integrity (SRI).** An `integrity="sha384-..."` attribute on a `<script>` from another
site: the browser hashes the downloaded file and refuses to run it if the hash differs. It turns a
CDN from "trusted" into "verified"; the hosted build avoids the CDN entirely.

**Content-hashed assets.** Putting a hash of the file's bytes in its name (`opening.8ac9dc3b29.js`)
means a changed file gets a new URL, so the old one can be cached "forever" (`immutable`) without
users ever seeing stale code after a deploy.

**Build-time vs runtime configuration.** Vite bakes `VITE_*` variables into the bundle when it
builds, so changing them needs a redeploy. The Docker image instead reads `config.json` at
runtime, so one image serves every environment; on Vercel the build *is* the deployment, so the
build writes that file.

**A circuit breaker in the browser.** When a service keeps failing, retrying every few seconds
only adds load and fills the screen with errors. The live console view counts failed polls per
service; after three it stops calling that service for 15 s and says so, then tries again. Reads
are retried with exponential backoff plus random jitter, so many open pages do not retry in step.

**Why decisions are not retried.** A read can be repeated safely; an approval runs a cluster
action. If the answer to a POST is lost, retrying could run the action twice, so the page sends a
decision once and relies on the server: the agent answers 409 to a second decision on the same
approval, which makes the operation idempotent from the caller's side.

**Vercel services and bindings.** Services let one Vercel project build several apps from one
repository and route paths to them on one domain; a service is private unless a top-level rewrite
points at it. A binding gives one service the internal URL of another as an environment variable,
but only server-side code can read it, so a browser app like this dashboard still needs public
backend URLs (here from `config.json`).
