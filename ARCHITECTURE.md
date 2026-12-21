# TraceGuard Architecture

## Current production shape

```text
instrumented workloads
        | OTLP
        v
OpenTelemetry Collector ---> Kafka: otlp_spans
                                  |
                                  v
                       predictor consumer group
                       spans -> 10 s windows -> model
                                  |
                    +-------------+-------------+
                    v                           v
             traceguard.risk              traceguard.alerts
                    |                           |
                    v                           v
                 API replicas              agent replicas
                    |                           |
                    +---------- PostgreSQL ---+
```

The predictor consumes `otlp_spans`, aggregates all services and call edges into a
shared time window, scores the window, and publishes keyed risk and alert messages.
API replicas read the risk topic independently. Agent replicas use a PostgreSQL-backed
work queue and Kafka consumer with manual commits.

## Important invariants

- A prediction window must contain the complete service/call-edge aggregate for that
  window. Partial windows must never be scored as if they were complete.
- Kafka offsets are committed only after the consumer effect is durable or the message
  is safely dead-lettered.
- Risk keys are deterministic by `window_start`; alert keys are deterministic by
  `incident_id`. Consumers must tolerate redelivery.
- Production model loading is fail-closed: an invalid or missing bundle prevents the
  predictor from becoming ready.
- Operational actions require a separate approval state and remain disabled by default.

## Current HA behavior

Multiple predictor pods join one Kafka consumer group. Kafka assigns each partition to
one member, so with the current one-partition spans topic there is one active scorer and
the remaining pods are hot standbys. Rebalance callbacks replay a bounded window and
recover the last published window/incident state from the output topics.

This provides failover, not active-active scale-out.

## Target scale-out architecture

Use a two-stage pipeline:

```text
OTLP -> raw spans topic (P partitions)
          |
          v
partial window builders (consumer group, many replicas)
          |
          v
window contribution topic (key = window_start, P2 partitions)
          |
          v
complete-window reducers (consumer group, many replicas)
          |
          v
model scoring -> risk/alerts -> API/agent
```

The first stage may scale by raw-span partition. The reducer stage owns a complete
window key, merges all expected contributions, applies an explicit watermark/late-data
policy, and only then runs the model. This preserves model semantics while allowing
multiple active workers.

## Trade-offs

- The two-stage design adds a Kafka topic, reducer state, watermark logic, and one
  window of latency. It is safer than naïvely increasing `otlp_spans` partitions.
- A single partition is simpler and preserves the current behavior, but throughput and
  failover capacity are bounded by one consumer.
- Kafka Streams/Flink would provide mature repartitioning and state stores, but adds a
  runtime dependency and operational surface. A Python reducer is smaller but requires
  stronger tests for late data, rebalance, and recovery.

No production partition-count change should happen until the target design is selected
and the acceptance tests in `SCALABILITY_PLAN.md` pass.
