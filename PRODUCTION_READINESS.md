# TraceGuard Production Readiness

Status: **not production-ready yet**. The repository has a production Helm chart,
security defaults, readiness tooling, and local verification. Production readiness
is blocked by external infrastructure evidence and by the predictor scaling design.

## Current status

| Area | Status | Evidence / blocker |
| --- | --- | --- |
| Application tests | Supported | The repository test suite has previously passed locally; rerun after each final mutation and in CI. |
| Helm validation | Supported | CI and `scripts/prod-readiness.*` render checks exist; a production values file and target cluster are required for final validation. |
| Model integrity | Implemented | Production requires a verified bundle and refuses silent fallback. |
| Kafka TLS/SASL | Implemented in chart/code | Requires real broker, CA, credentials, topics, and connectivity evidence. |
| PostgreSQL | Implemented in chart/code | Requires a managed TLS PostgreSQL instance, migrations, backup, and restore evidence. |
| OIDC | Implemented in chart/code | Requires a real issuer, audience, role mapping, and token smoke tests. |
| RBAC/network policy | Implemented with safe defaults | Production action RBAC is disabled by default; validate rendered and live permissions. |
| Observability | Partially implemented | Metrics, logs, dashboards, and alerts exist; alert delivery and operational ownership need staging evidence. |
| Predictor HA | Standby failover only | `otlp_spans` currently has one partition. Increasing replicas alone does not create active-active scoring. |
| Predictor horizontal scaling | Not implemented | Requires a partition-safe aggregation/reduction design; see `SCALABILITY_PLAN.md`. |
| Load testing | Not completed | No production-like throughput, lag, failover, or recovery benchmark has been run. |
| Disaster recovery | Procedure defined, evidence missing | Backup/restore and Kafka replay drills must be executed by platform owners. |

## Prioritized gaps

### P0 — before any production traffic

1. Supply a verified production Kubernetes context, approved registry, immutable image
   tag, Kafka, PostgreSQL, OIDC, DNS, ingress, and TLS details.
2. Create and validate the private production values file and required Kubernetes
   Secrets. Never place secret contents in Git or Helm arguments.
3. Run Helm lint, strict manifest validation, migration validation, rollout checks,
   readiness checks, and authenticated API/agent smoke tests.
4. Keep `agent.rbac.allowActions=false` until approval, audit, and operator-role tests
   pass in staging.
5. Establish PostgreSQL backups and execute a restore test before enabling the agent.

### P1 — before declaring production-ready

1. Run the load and failure scenarios in `PERFORMANCE_TEST_PLAN.md` against production-
   like Kafka, PostgreSQL, and Kubernetes capacity.
2. Prove predictor failover does not duplicate or omit risk windows beyond the stated
   recovery objective.
3. Decide whether the single-partition predictor is sufficient for the expected load.
   If not, implement the two-stage design in `SCALABILITY_PLAN.md`.
4. Configure alert routing and on-call ownership for predictor availability, Kafka lag,
   DLQ growth, database failure, fallback mode, and ingress/API errors.

### P2 — operational maturity

1. Add signed image attestations and registry admission enforcement.
2. Exercise rollback and disaster recovery quarterly.
3. Add multi-application and unseen-fault evaluation before using model quality as a
   paging guarantee.

## Acceptance gate

TraceGuard may be called production-ready only when all P0 items pass, all P1 items
have fresh evidence, and the service owner accepts the remaining model limitations.
Local kind success is not evidence for any external dependency, capacity, backup, or
recovery criterion.
