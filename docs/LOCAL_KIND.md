# Local deployment on kind (development only)

This runs the production Helm chart on the project's own kind cluster so that the chart, the
images and the service wiring can be tested end to end. It is **not** production and stands in
for nothing in production:

- Kafka and PostgreSQL are throwaway, single-node, plaintext pods in the `traceguard-deps`
  namespace (`deploy/local/deps.yaml`).
- OIDC uses a static JWKS made from a key generated into the Git-ignored `.local/` directory
  (`scripts/local_oidc.py`), not an identity provider.
- There is no ingress controller and no TLS; access is by `kubectl port-forward`.
- `deploy/helm/traceguard/values-local.yaml` sets `localDevelopment: true` and
  `pullPolicy: Never`; the chart refuses both when `environment: prod`.

The release itself runs with `environment: staging`, so the strict checks (OIDC required, model
required, PostgreSQL required) stay on, and `agent.rbac.allowActions` is `false`.

Production instructions are in [DEPLOYMENT.md](DEPLOYMENT.md). Nothing here may be used for them.

## Target

Only the kind context `kind-traceguard` (cluster `traceguard`, node `traceguard-control-plane`,
API server on `https://127.0.0.1:<port>`). `scripts/local-deploy.sh` refuses any other context,
any non-loopback API server and any other node name. The second kind context on this machine,
`kind-private-relay`, belongs to a different project and is never used.

## Run it (Windows)

In PowerShell, `bash` resolves to the WSL shim (`C:\Windows\System32\bash.exe`), which fails
because no WSL distribution is installed. Call Git Bash explicitly:

```powershell
docker build -t traceguard-api:local .      # the two images values-local.yaml expects
docker build -t traceguard-web:local web
& "C:\Program Files\Git\bin\bash.exe" scripts/local-deploy.sh
```

The script checks the target, loads the two images into kind, creates the dev namespaces and
Secrets (random dev PostgreSQL password, generated JWKS), deploys Kafka/PostgreSQL, creates the
topics and runs `helm upgrade --install traceguard ... -f values-local.yaml --wait`. Re-running it
is safe: the dev password is read back from its Secret, the topic Job runs again, and the image
IDs are pod annotations, so rebuilt `:local` images roll the pods.

## Check it

```powershell
kubectl --context kind-traceguard -n traceguard get pods
$pf = Start-Process kubectl -ArgumentList '--context','kind-traceguard','-n','traceguard','port-forward','svc/traceguard-api','18000:8000' -PassThru -WindowStyle Hidden
Start-Sleep 3
curl.exe -s http://127.0.0.1:18000/readyz          # {"ready":true,"checks":{...,"model":true,"kafka_connected":true}}
$token = & .venv\Scripts\python.exe scripts\local_oidc.py mint --role viewer   # a dev-only JWT
curl.exe -s -H "Authorization: Bearer $token" http://127.0.0.1:18000/health
Stop-Process -Id $pf.Id
```

To push data through the whole pipeline, port-forward the collector
(`svc/traceguard-otel-collector 14318:4318`) and run
`.venv\Scripts\python.exe scripts\local_synth_spans.py --seconds 300`. The spans are
**synthetic**: they prove the plumbing (collector, Kafka, predictor, risk and alert topics, API,
agent, PostgreSQL). Any alert they raise comes from made-up traffic, not from the model.

## Notes
- The backend image ships without kubectl (see "Agent without kubectl" in DEPLOYMENT.md), so
  on the local release the agent's log, deploy, config-change and pod-state tools report
  "kubectl is not installed in this image". The running local release still has the old image
  until `scripts/local-deploy.sh` is re-run with a rebuilt `traceguard-api:local`.

- `kind load docker-image` fails on multi-arch images from Docker Desktop ("content digest not
  found"), so only the two TraceGuard images are loaded; Kafka, PostgreSQL and the collector are
  pulled by the cluster.
- kind's host port mappings are fixed when the cluster is created, so there is no local ingress.
  Ingress/TLS are covered only by the production render checks (`scripts/ci/helm-checks.sh`).
- Git Bash rewrites `/opt/...` arguments to `kubectl exec`; set `MSYS_NO_PATHCONV=1` for those.

## What this deployment found

Two chart bugs that would also have broken production, both fixed and guarded in CI:

1. `api.maxBodyBytes: 1000000` rendered as `TG_MAX_BODY_BYTES=1e+06` (Helm reads YAML numbers as
   floats) and the API refused to start. Numeric env values now go through the `traceguard.num`
   helper: integral values print as integers, fractions are kept, and a non-number fails the
   render instead of silently becoming 0.
2. The web gateway's nginx config was mounted where the image never reads it, so `/api/` and
   `/agent/` were not proxied. It now replaces the image's `default.conf.template`.
