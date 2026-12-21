# TraceGuard production deployment

The Helm chart is the production deployment. The existing kind + Docker Compose workflow is
for local demos only. The chart expects Kafka, PostgreSQL, an OIDC identity provider, a TLS
terminator/Ingress controller, and a Prometheus installation to be provided by the platform.
It intentionally does not create those stateful or identity services.

Read the evidence-based readiness status in [`PRODUCTION_READINESS.md`](../PRODUCTION_READINESS.md),
the target architecture in [`ARCHITECTURE.md`](../ARCHITECTURE.md), and the operational
documents for [scalability](../SCALABILITY_PLAN.md), [security](../SECURITY_CHECKLIST.md),
[performance](../PERFORMANCE_TEST_PLAN.md), [disaster recovery](../DISASTER_RECOVERY.md), and
the [production runbook](../PRODUCTION_RUNBOOK.md). These documents distinguish local
verification from production evidence and do not authorize deployment.

## Build and publish

Build both images from a clean checkout and publish immutable release tags or digests:

```bash
docker build --file Dockerfile --tag ghcr.io/adityasystems99/traceguard:<tag> .
docker build --file web/Dockerfile --tag ghcr.io/adityasystems99/traceguard-web:<tag> web
docker push ghcr.io/adityasystems99/traceguard:<tag>
docker push ghcr.io/adityasystems99/traceguard-web:<tag>
```

Use a version tag or digest in Helm values; never use `latest`.

## Required secrets

Create these secrets outside Helm and grant access only to the TraceGuard namespace:

- `traceguard-kafka`: `username` and `password` for the Kafka SASL account.
- `traceguard-kafka-ca`: `ca.crt` and, when using mutual TLS, the client certificate/key fields.
- `traceguard-postgres`: `url` containing a TLS-enabled `postgresql://` URL.
- An OIDC signing-key secret only when discovery is unavailable; otherwise use the issuer's HTTPS
  discovery endpoint.

The agent's Kubernetes service account is intentionally granted only the configured read and
approved action permissions. Review `agent.rbac.allowActions` before enabling scaling or rollout
undo actions.

## Install or upgrade

Copy `deploy/helm/traceguard/values-prod.example.yaml` to a private file, replace all example
values, and validate it before installing:

```bash
# helm template, not helm lint, is the guard check: lint only logs the chart's fail() checks.
helm template traceguard deploy/helm/traceguard -n traceguard \
  -f values-prod.yaml | kubeconform -strict -summary -kubernetes-version 1.30.0
helm upgrade --install traceguard deploy/helm/traceguard -n traceguard \
  --create-namespace -f values-prod.yaml --wait --timeout 10m
```

The full gated procedure (readiness gate, Secrets, approvals) is in [DEPLOYMENT.md](DEPLOYMENT.md);
run nothing above until that gate passes and the release is approved.

The migration Job runs before the agent deployment. Verify that it completed, then check:

```bash
kubectl -n traceguard get pods,job,ingress
kubectl -n traceguard rollout status deploy/traceguard-<release>-api
kubectl -n traceguard rollout status deploy/traceguard-<release>-predictor
kubectl -n traceguard logs job/traceguard-<release>-migrate
```

## Smoke checks

Use the Ingress URL and an OIDC access token:

```bash
curl -fsS https://traceguard.example.com/healthz
curl -fsS https://traceguard.example.com/api/readyz
curl -fsS -H "Authorization: Bearer $TOKEN" https://traceguard.example.com/api/me
curl -fsS https://traceguard.example.com/agent/readyz
```

The predictor must report `ready: true` and `model: true`. A production-like deployment refuses
to start with a missing or invalid model bundle and never silently falls back to the SLO rule.

## Operations

- Alert on `TraceGuardPredictorNoActiveReplica`, Kafka lag, dead-letter growth, API/agent
  availability, database failures, and `TraceGuardFallbackModeActive`.
- Back up PostgreSQL and Kafka according to the platform's retention policy.
- Roll back with the previous immutable image tag and Helm revision:
  `helm rollback traceguard <revision> -n traceguard`.
- Promote a new model only after validating its manifest/checksum and staging smoke tests.
- Keep `agent.rbac.allowActions=false` until the approval workflow and operator roles are tested.

The model's historical evaluation is not a production SLO guarantee. In particular, unseen fault
types performed weakly in the recorded evaluation; monitor alert quality and tune thresholds using
production-like traces before enabling paging or approved operational actions.
