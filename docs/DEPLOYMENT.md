# Production deployment

This runbook prepares a release but does not select a cluster or registry for you. The
production values file is private, external credentials stay in Kubernetes Secrets, and the
incident agent's action RBAC remains disabled.

## Local preflight

Helm must be on `PATH`; on this Windows workstation it is installed at
`C:\Users\KIIT\bin\helm.exe`, and that directory has been added to the user PATH. Restart
already-open terminals/VS Code if `helm` is not yet resolved. Docker Desktop must be running
for image builds. Neither local Docker nor a reachable local `kind` context is a substitute
for production access.

```powershell
helm lint deploy/helm/traceguard `
  --values deploy/helm/traceguard/values-prod.example.yaml `
  --set-string image.repository=registry.invalid/traceguard `
  --set-string image.tag=preflight `
  --set-string web.image.repository=registry.invalid/traceguard-web `
  --set-string web.image.tag=preflight `
  --set-string kafka.bootstrap=kafka.invalid:9093 `
  --set-string auth.oidc.issuer=https://idp.invalid/issuer `
  --set-string auth.oidc.audience=preflight `
  --set-string corsOrigins=https://traceguard.invalid `
  --set-string ingress.host=traceguard.invalid
```

The chart intentionally rejects `__REPLACE_ME__` when `environment: prod`. The example above
uses reserved `.invalid` endpoints solely to test rendering; it must never be deployed.

## Values and required Kubernetes Secrets

Copy `deploy/helm/traceguard/values-prod.example.yaml` to the ignored
`deploy/helm/traceguard/values-prod.yaml`. Replace every placeholder with approved production
values. Do not put secret contents in YAML, command-line `--set` arguments, or source control.

| Secret | Keys and format | Required when |
| --- | --- | --- |
| `traceguard-kafka` | `username` and `password`, UTF-8 SASL credentials | `SASL_SSL` or `SASL_PLAINTEXT` (the production template uses `SASL_SSL`) |
| `traceguard-kafka-ca` | `ca.crt`, PEM CA bundle | Only when Kafka's CA is not in the container's system trust store; if not created, set `kafka.tls.existingSecret: ""` |
| `traceguard-postgres` | `url`, UTF-8 PostgreSQL URL with TLS, e.g. `postgresql://USER:PASSWORD@HOST:5432/DB?sslmode=verify-full` | Incident agent enabled (production template enables it) |
| `traceguard-tls` | `tls.crt` and `tls.key`, PEM certificate/private key | Unless cert-manager provisions this named Secret from `ingress.certManagerClusterIssuer` |
| `traceguard-registry` | `.dockerconfigjson`, Kubernetes type `kubernetes.io/dockerconfigjson` | Only for a private image registry; add it to `imagePullSecrets` |
| `traceguard-llm` | `anthropic-api-key` | Only if enabling the optional Anthropic planner |
| configured OIDC JWKS Secret | Key from `auth.oidc.jwksFile.key` (default `jwks.json`), JSON JWKS document | Only when using static JWKS instead of issuer discovery |
| configured oauth2-proxy Secret | `client-id`, `client-secret`, `cookie-secret` (32 random bytes, base64-encoded) | Only when enabling `authProxy` |

OIDC issuer, audience, Kafka bootstrap, ingress hostname, and CORS origin are public
configuration values, not credentials. Obtain them from the OIDC application/provider, Kafka
administrator, DNS owner, and ingress/certificate administrator respectively. The PostgreSQL
URL itself is secret. Use the database provider's TLS CA trust chain when validating its
certificate.

### Provision secrets without putting values in command arguments

From an interactive PowerShell console, run the helper with a context you have independently
verified. It displays the selected API server, requires typing the exact context name, and
uses an ACL-restricted temporary directory that is removed on exit. Secure prompts collect
Kafka and database credentials; optional prompts accept a CA file, private-registry login,
and manually managed TLS files.

```powershell
.\scripts\provision-prod-secrets.ps1 -Context '<verified-production-context>' -Namespace traceguard-prod
```

The registry login is interactive; never pass a registry password with `--password` or
`--password-stdin` from a saved literal. The helper uses a temporary isolated Docker config to
create the pull Secret. Add this to the private values file only if you chose a private
registry:

```yaml
imagePullSecrets:
  - name: traceguard-registry
```

For the optional LLM/JWKS/oauth2-proxy Secrets, create files with user-only access and use
`kubectl create secret generic ... --from-file=...` with an explicitly verified
`--context` and `--namespace`. Feed generated YAML directly to `kubectl apply -f -`; never
print it, commit it, or use `--from-literal` for a credential. The filenames must match the
keys listed above.

## Build, tag, and push only to an approved registry

Choose the registry and immutable release tag with the service owner. These commands do not
push unless the explicit `docker push` lines are run. `docker login` prompts interactively;
do not place registry credentials in command arguments.

```powershell
$registry = '<approved-registry>/<approved-project>'
$version = '<immutable-release-tag>'
$revision = (git rev-parse --short HEAD)

docker build --pull --build-arg VERSION=$version --build-arg REVISION=$revision `
  --tag traceguard-api:release --file Dockerfile .
docker build --pull --build-arg VERSION=$version --build-arg REVISION=$revision `
  --tag traceguard-web:release --file web/Dockerfile web

docker login '<approved-registry-host>'
docker tag traceguard-api:release "$registry/traceguard:$version"
docker tag traceguard-web:release "$registry/traceguard-web:$version"
docker push "$registry/traceguard:$version"
docker push "$registry/traceguard-web:$version"
```

Set both `image.repository` values and immutable tags in private `values-prod.yaml` to the
matching pushed image references. Do not run these commands against a registry until its
owner approves the destination and credentials are available.

## Deploy only after production access and values are verified

List contexts and inspect the chosen cluster before any mutation. Never infer that the current
context is production.

```powershell
$context = '<verified-production-context>'
$namespace = 'traceguard-prod'
kubectl config get-contexts
kubectl --context $context cluster-info
kubectl --context $context get nodes

helm lint deploy/helm/traceguard --values deploy/helm/traceguard/values-prod.yaml
helm upgrade --install traceguard deploy/helm/traceguard `
  --kube-context $context --namespace $namespace --create-namespace `
  --values deploy/helm/traceguard/values-prod.yaml `
  --wait --timeout 15m
```

Do not run the install command until the context is confirmed as production, all placeholders
are removed, required Secrets exist in the target namespace, image tags have been pushed, and
the release is approved. The chart enforces OIDC, TLS ingress, explicit CORS, encrypted Kafka,
the model requirement, and removal of production placeholders. It does not verify that
external systems or Secret values are valid.

## Post-deployment smoke tests

```powershell
kubectl --context $context --namespace $namespace get deployments,pods,services
kubectl --context $context --namespace $namespace rollout status deployment/traceguard-api --timeout=5m
kubectl --context $context --namespace $namespace rollout status deployment/traceguard-predictor --timeout=5m
kubectl --context $context --namespace $namespace rollout status deployment/traceguard-agent --timeout=5m
kubectl --context $context --namespace $namespace rollout status deployment/traceguard-web --timeout=5m
```

In a second terminal, start port forwards and call the app's health/readiness endpoints:

```powershell
kubectl --context $context --namespace $namespace port-forward service/traceguard-api 18000:8000
# In another terminal:
curl.exe --fail --show-error http://127.0.0.1:18000/healthz
curl.exe --fail --show-error http://127.0.0.1:18000/readyz
```

Then verify public DNS, trusted TLS, and the gateway from an approved network:

```powershell
curl.exe --fail --show-error --head "https://<production-domain>/"
curl.exe --fail --show-error "https://<production-domain>/api/healthz"
```

Readiness requires working dependencies; a non-2xx response is a deployment failure to
investigate, not a successful smoke test. Review pod events and logs before declaring the
release healthy:

```powershell
kubectl --context $context --namespace $namespace get events --sort-by=.lastTimestamp
kubectl --context $context --namespace $namespace logs deployment/traceguard-api --all-containers
```

---

## Local deployment on kind (development only)

Verified 2026-12-21 on the `kind-traceguard` cluster (the project's own, loopback API server).
It stands in for nothing in production: Kafka and PostgreSQL are throwaway plaintext pods in the
`traceguard-deps` namespace, and OIDC uses a static JWKS from a key generated into the
Git-ignored `.local/` directory. The release itself uses `environment: staging`, so the strict
checks (OIDC, model required, PostgreSQL required) stay on. `agent.rbac.allowActions=false`.

```bash
docker build -t traceguard-api:local .            # the two images the local values expect
docker build -t traceguard-web:local web
bash scripts/local-deploy.sh                      # checks the target, loads images, secrets, deps, helm install
python scripts/local_oidc.py mint --role viewer   # a test JWT (viewer | operator | admin)
kubectl --context kind-traceguard -n traceguard port-forward svc/traceguard-api 18000:8000 &
sleep 3
curl -s localhost:18000/readyz                    # {"ready":true,"checks":{...,"model":true,...}}
curl -s -H "Authorization: Bearer $(python scripts/local_oidc.py mint)" localhost:18000/health
python scripts/local_synth_spans.py --seconds 300 # SYNTHETIC spans (needs: port-forward otel-collector 14318:4318)
```

Files: `deploy/helm/traceguard/values-local.yaml`, `deploy/local/deps.yaml`,
`scripts/local-deploy.sh`, `scripts/local_oidc.py`, `scripts/local_synth_spans.py`.

Notes:
- `kind load docker-image` fails on multi-arch images from Docker Desktop ("content digest not
  found"), so only our two images are loaded; Kafka, PostgreSQL and the collector are pulled by
  the cluster.
- kind has no ingress controller and its host port mappings are fixed at creation, so the local
  release uses port-forward (`ingress.enabled: false`). TLS/ingress is exercised only by the
  production render checks, not by a running ingress.
- Re-running `local-deploy.sh` is safe: the dev Postgres password is read back from its Secret,
  the topic Job runs again, and the image IDs are pod annotations, so rebuilt `:local` images roll
  the pods. `values-local.yaml` sets `localDevelopment: true`, which the chart refuses in prod.
- Git Bash rewrites `/opt/...` arguments to `kubectl exec`; set `MSYS_NO_PATHCONV=1`.
- The synthetic spans prove the plumbing (collector, Kafka, predictor, risk and alert topics, API,
  agent, PostgreSQL). Any alert they raise is an artefact of made-up traffic, not a model result.

Two chart bugs were found and fixed by this deployment (both would also have hit production):
1. `api.maxBodyBytes: 1000000` rendered as `TG_MAX_BODY_BYTES=1e+06` (Helm parses YAML numbers as
   floats), and the API refused to start. The numeric env values now go through `int64`.
2. The web gateway ConfigMap was mounted at `/etc/nginx/conf.d`, but the image only includes the
   config rendered into `/tmp/nginx/conf.d` from its template, so `/api/` and `/agent/` were never
   proxied (the SPA's `index.html` was returned instead). The gateway config now replaces
   `/etc/nginx/templates/default.conf.template`. CI has regression checks for both.

## Production checklist (status: BLOCKED on external inputs)

Run `bash scripts/prod-readiness.sh [<production-context>]` at any time; it is read-only. It
renders the chart with the private values, reads the required Secret names from them (Kafka SASL
and CA, PostgreSQL, TLS unless cert-manager issues it, pull secrets) and checks they exist, and
refuses any `kind-`/loopback context. `READY` still needs a human to approve the push and deploy.

| # | Input | Owner | Needed for |
| --- | --- | --- | --- |
| 1 | Production cluster context, verified by a human as production (not `kind-*`) | platform owner | every `kubectl`/`helm` step |
| 2 | Approved registry + project, push credentials, immutable release tag | registry owner | image push, `image.repository`/`tag` |
| 3 | Kafka bootstrap (`host:9093`), SASL user/password, CA bundle if private; topics created beforehand: `otlp_spans` (ONE partition), `traceguard.risk`, `traceguard.alerts`, `traceguard.dlq`, each allowing 10 MB messages (`max.message.bytes=10485760`; the collector sends batches up to 10 MB) | Kafka admin | `kafka.*`, Secrets `traceguard-kafka`, `traceguard-kafka-ca` |
| 4 | PostgreSQL URL with TLS (`sslmode=verify-full`), database and user | DBA | Secret `traceguard-postgres` |
| 5 | OIDC issuer URL and audience (client id), role-claim mapping | IdP admin | `auth.oidc.*` |
| 6 | Production domain, DNS record to the ingress, TLS cert or cert-manager ClusterIssuer; an ingress controller in the cluster | DNS/ingress owner | `ingress.*`, `corsOrigins`, Secret `traceguard-tls` |
| 7 | Written release approval | service owner | pushing and deploying |

Order of operations (do not skip the confirmation steps):

```bash
# 0. Confirm the target. Stop if this is not the production cluster.
CTX='<verified-production-context>'; NS=traceguard-prod
kubectl config get-contexts; kubectl --context "$CTX" cluster-info; kubectl --context "$CTX" get nodes

# 1. Private values: copy the example, replace every __REPLACE_ME__ (file is Git-ignored).
cp deploy/helm/traceguard/values-prod.example.yaml deploy/helm/traceguard/values-prod.yaml

# 2. Secrets (interactive prompts, nothing in argv or history). See "Provision secrets" above.
powershell.exe -NoProfile -File scripts/provision-prod-secrets.ps1 -Context "$CTX" -Namespace "$NS"   # interactive console
kubectl --context "$CTX" -n "$NS" get secrets          # names only: kafka, postgres, tls (+ca, registry)

# 3. Images (ONLY after the registry owner approves). Build with version/revision labels, then push.
REG='<approved-registry>/<project>'; VER='<immutable-tag>'
docker build --build-arg VERSION=$VER --build-arg REVISION=$(git rev-parse --short HEAD) -t $REG/traceguard:$VER .
docker build --build-arg VERSION=$VER --build-arg REVISION=$(git rev-parse --short HEAD) -t $REG/traceguard-web:$VER web
docker login '<registry-host>'                          # interactive
docker push $REG/traceguard:$VER && docker push $REG/traceguard-web:$VER

# 4. Gate, then deploy.
bash scripts/prod-readiness.sh "$CTX"                  # must print READY
helm lint deploy/helm/traceguard -f deploy/helm/traceguard/values-prod.yaml
helm upgrade --install traceguard deploy/helm/traceguard --kube-context "$CTX" -n "$NS" \
  --create-namespace -f deploy/helm/traceguard/values-prod.yaml --wait --timeout 15m
```

TLS and ingress: install an ingress controller (the chart's NetworkPolicy expects it in the
`ingress-nginx` namespace; change `networkPolicy.ingressControllerNamespaceSelector` otherwise),
point the DNS record at it, and either create `traceguard-tls` from your certificate
(`kubectl create secret tls traceguard-tls --cert=... --key=...`) or set
`ingress.certManagerClusterIssuer` so cert-manager creates it.

Production smoke tests (after rollout; every one must pass):

```bash
kubectl --context "$CTX" -n "$NS" rollout status deploy/traceguard-{api,predictor,agent,web} --timeout=5m
kubectl --context "$CTX" -n "$NS" get pods                # all Ready, no restarts climbing
helm --kube-context "$CTX" -n "$NS" status traceguard   # STATUS: deployed (a failed migrate hook fails the release;
                                                        # the hook Job is deleted after success)
kubectl --context "$CTX" -n "$NS" port-forward svc/traceguard-api 18000:8000 &
kubectl --context "$CTX" -n "$NS" port-forward svc/traceguard-agent 18001:8001 &
sleep 3
curl -fsS localhost:18000/readyz        # ready:true, checks.model:true, checks.kafka_connected:true
curl -fsS localhost:18001/readyz        # db:true, migrations:true (applied schema), kafka_connected:true
curl -fsS "https://<domain>/healthz"; curl -s -o /dev/null -w '%{http_code}\n' "https://<domain>/api/health"  # 401 without a token
# With a real token from your IdP (viewer role): /api/health returns model + kafka_connected.
curl -fsS -H "Authorization: Bearer $TOKEN" "https://<domain>/api/health"
# For every namespace in agent.kube.actionNamespaces (default: default) the answer must be "no":
kubectl --context "$CTX" -n default auth can-i patch deployments --as=system:serviceaccount:$NS:traceguard-agent
```
