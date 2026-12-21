# Predictor Scalability Plan

## Decision required

Do not change `otlp_spans` from one partition to multiple partitions while the current
`SpanPipeline` remains the scoring owner. Each predictor would see only part of a
window and could publish a partial risk score.

## Phase 1 — baseline and capacity envelope

Measure the current single-partition predictor with the scenarios in
`PERFORMANCE_TEST_PLAN.md`. Record spans/sec, windows/sec, inference p50/p95/p99,
consumer lag, publish failures, CPU, memory, and failover recovery time.

Acceptance:

- Sustained load remains below the agreed lag threshold for 30 minutes.
- No missing or duplicate window keys after a controlled restart.
- Recovery meets the agreed RTO and produces no unbounded DLQ growth.

## Phase 2 — contribution topic

Add a versioned `traceguard.window_contributions` topic. Raw-span workers emit one
contribution per `(window_start, service/call-edge shard)` with:

- schema version;
- source partition and offset range;
- window start/end and watermark;
- additive counters and mergeable percentile state;
- deterministic contribution id.

Contributions are keyed by a stable shard key for raw-stage distribution. Producers must
be idempotent and consumers must commit only after the contribution is accepted.

Acceptance:

- Replaying a raw Kafka range yields the same contribution set.
- Duplicate contribution ids do not change reducer state.
- Malformed contributions go to DLQ with source metadata.

## Phase 3 — complete-window reducer

Reducers consume contributions keyed by `window_start`. They maintain bounded state in a
durable local/state-store strategy and emit a complete window only after the watermark
passes the configured lateness bound. The reducer must distinguish:

- complete window;
- late contribution;
- missing contribution / timeout;
- duplicate contribution;
- schema incompatibility.

Acceptance:

- A fixture with contributions delivered in arbitrary order produces the same window as
  ordered delivery.
- Late data follows a documented policy and is counted.
- A reducer restart restores state or deterministically rebuilds it from Kafka.
- Exactly one scoring result is accepted per `(model_version, window_start)` key, with
  safe redelivery behavior.

## Phase 4 — active-active scoring

Scale reducers and predictors to the number of reducer partitions. Keep API and agent
replicas independently scalable. Add dashboards for assignment count, reducer watermark,
window completion delay, lag, duplicate rate, and recovery duration.

Acceptance:

- At least two scoring replicas are active on distinct partitions under load.
- Stopping one active replica causes reassignment within the SLO and no permanent gap.
- A controlled replay produces no contradictory risk state or duplicate incident opens.
- Load test demonstrates linear or near-linear throughput improvement before saturation.

## Rollout and rollback

Introduce new topics and consumers behind a feature flag. Run shadow reducers first,
compare output keys and scores with the current single-partition path, then switch the
publisher. Roll back by stopping the new consumer group and resuming the old group; do
not shrink Kafka partitions as a rollback operation.
