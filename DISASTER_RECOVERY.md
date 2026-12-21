# TraceGuard Disaster Recovery

## Recovery objectives

RPO and RTO are **not yet approved**. The platform owner must set them separately for:

- Kafka raw spans and risk/alert topics;
- PostgreSQL agent state and audit history;
- model bundles and Helm values;
- dashboards and alert rules.

## Backup requirements

- Kafka: retain raw spans and output topics according to the approved incident
  investigation window; document broker replication and topic configuration.
- PostgreSQL: encrypted automated backups, point-in-time recovery, and a separate-region
  copy where required.
- Model artifacts: immutable registry artifacts plus checksum/manifest retained with the
  release record.
- Configuration: store only non-secret Helm/chart configuration in Git; keep private
  values and secret references in the approved secret/configuration system.

## Restore drills

1. Restore PostgreSQL into an isolated namespace and run migrations/read-only validation.
2. Restore or re-provision Kafka topics with the required partition count and retention.
3. Deploy the last known-good immutable images and model bundle.
4. Replay a bounded Kafka range and verify idempotent incident/audit behavior.
5. Run authenticated health, readiness, API, agent, and dashboard checks.
6. Record elapsed time, data loss, duplicate events, and operator actions.

Acceptance: restore meets the approved RPO/RTO, migrations complete, no secret values
appear in logs, and the replay result is reconciled with the source offsets.

## Failure recovery

- Use `helm rollback` to the previous immutable release for application regressions.
- Do not roll back by changing Kafka partition counts.
- Keep predictor action RBAC disabled during recovery unless an approved operator enables it.
- Treat readiness failures as a failed recovery until Kafka, model, and database checks pass.
- After recovery, inspect Kafka lag, DLQ growth, database errors, duplicate rates, and alert
  delivery before reopening paging.
