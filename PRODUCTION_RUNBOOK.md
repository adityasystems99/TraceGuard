# TraceGuard Production Runbook

## Preflight

1. Verify the Kubernetes context is the intended production cluster.
2. Verify the approved registry, immutable image tag, private values file, and required
   Secrets. Never use local kind values or stand-in Kafka/PostgreSQL.
3. Run the read-only readiness gate (Windows PowerShell; exact steps and flags in
   [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\prod-readiness.ps1 `
  -Context '<verified-production-context>' -ExpectServer '<verified-api-server-url>'
```

   On Linux/macOS: `scripts/prod-readiness.sh --context ... --expect-server ...`. In
   PowerShell, plain `bash` is the WSL shim on this workstation; use the `.ps1` wrapper.
4. Require exit code 0 (`PREFLIGHT PASSED`). It renders the chart with `helm template` and checks
   the guards; `helm lint` alone is not a gate because it only logs the chart's `fail` checks.
   A passing preflight is a gate, not evidence of a healthy release.
5. Confirm `agent.rbac.allowActions=false` for the first release.

## Deployment

```bash
helm upgrade --install traceguard deploy/helm/traceguard \
  --kube-context "$CTX" --namespace "$NS" --create-namespace \
  --values deploy/helm/traceguard/values-prod.yaml \
  --wait --timeout 15m
```

The migration hook must complete before the agent is considered available.

## Verification

- Check all deployments and pods are Ready with no restart loop.
- Check `/healthz` and `/readyz` for API, predictor, and agent.
- Check predictor model verification, Kafka connectivity, and active/standby state.
- Check Kafka lag, DLQ, publish failures, database errors, and alert rules.
- Obtain a real OIDC token and verify viewer access; verify unauthenticated protected
  routes return 401.
- Verify the dashboard through the TLS ingress and API proxy routes.

## Rollback

```bash
helm history traceguard --namespace "$NS" --kube-context "$CTX"
helm rollback traceguard <previous-revision> --namespace "$NS" \
  --kube-context "$CTX" --wait --timeout 15m
```

After rollback, repeat readiness and smoke checks and inspect migration compatibility.

## Incident response

- Kafka lag: check broker health, consumer assignments, predictor readiness, and DLQ.
- No active predictor: inspect rollout, model load, Kafka group membership, and resource
  pressure; do not increase partitions as an emergency fix.
- API unavailable: check readiness, dependencies, ingress, and recent image/config changes.
- Agent backlog: check PostgreSQL, leases, worker errors, and duplicate/idempotency metrics.
- Model fallback: production should fail readiness; stop paging on fallback predictions until
  the verified bundle is restored.

Every incident must record release, image digests, model checksum, Kafka offsets, timeline,
operator actions, and the final rollback/recovery decision.
