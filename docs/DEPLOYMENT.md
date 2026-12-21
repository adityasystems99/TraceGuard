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
