# TraceGuard Performance Test Plan

## Goals

Measure capacity, latency, lag, failure recovery, and resource behavior without treating
the local kind cluster as production evidence. Tests must use synthetic data clearly
labelled as synthetic and a production-like Kafka/PostgreSQL/Kubernetes environment.

## Workload profiles

| Profile | Input | Duration | Purpose |
| --- | --- | --- | --- |
| Baseline | normal trace rate | 30 min | establish CPU, memory, lag, and latency |
| Peak | 2x expected rate | 30 min | test saturation and autoscaling |
| Burst | 5x rate for 5 min | 15 min | test queueing and recovery |
| Poison | malformed/oversized messages | 15 min | validate DLQ and forward progress |
| Kafka interruption | broker unavailable/reconnect | 10 min | validate retries, readiness, and recovery |
| Predictor failover | stop active scorer | 15 min | validate rebalance and duplicate/gap policy |
| Database interruption | PostgreSQL failover | 15 min | validate agent work queue leases and retry |

## Measurements

- OTLP accepted spans/sec and rejected spans/sec.
- Predictor windows/sec, inference p50/p95/p99, end-to-end window delay.
- Kafka consumer lag by topic/partition and DLQ rate.
- Risk/alert publish success, error, dropped, and delivery latency.
- API request rate, p50/p95/p99, 4xx/5xx, readiness transitions.
- Agent queue depth, lease age, processing duration, retry count, and escalation delay.
- CPU, memory, restarts, throttling, and network saturation per component.

## Pass criteria

The service owner must supply numeric thresholds before execution. Recommended initial
criteria are:

- no unbounded lag during baseline;
- p95 API latency below the API SLO;
- no unexplained duplicate incident opens;
- zero lost windows in a controlled replay, or a documented bounded loss policy;
- DLQ messages are observable and replayable;
- failover and dependency recovery meet the agreed RTO;
- no OOM, CPU throttling, or restart loop at the target rate.

## Execution controls

Use a dedicated test namespace and Kafka topics. Tag all generated traffic and metrics
with the test id. Capture manifests, image digests, dashboards, Prometheus snapshots,
Kafka offsets, and logs. Do not run destructive fault tests against production.
