# Production deployment

Status (2026-12-21): **prepared, BLOCKED on external inputs.** No production cluster, registry,
Kafka, PostgreSQL, OIDC provider, domain or certificate has been supplied, so nothing has been
pushed or deployed. The wider readiness gates (load/failover tests, backup/restore drill,
predictor scaling decision) are in [PRODUCTION_READINESS.md](../PRODUCTION_READINESS.md).

This file is production only. The local kind development deployment is described separately in
[LOCAL_KIND.md](LOCAL_KIND.md); nothing local (kind contexts, `values-local.yaml`, the dev
Kafka/PostgreSQL pods, `.local/` keys) may be used here, and the tooling refuses it.

## Workstation notes (Windows)

- Use **Windows PowerShell** with the `.ps1` scripts below. In PowerShell, `bash` resolves to the
  WSL shim (`C:\Windows\System32\bash.exe`), which fails because no WSL distribution is installed.
  Where a bash script is needed, call Git Bash explicitly: `& "C:\Program Files\Git\bin\bash.exe" ...`.
- The readiness gate finds the project Python at `.venv\Scripts\python.exe` (create it with
  `make venv` in Git Bash), and finds `helm`/`kubectl` on PATH or in `%USERPROFILE%\bin`, so a
  terminal opened before a PATH change still works.
- Run everything from the repository root.

## What only the owner can supply

| # | Input | Where it comes from | Goes into |
| --- | --- | --- | --- |
| 1 | Production kube context **and** its API server URL (plus, ideally, the `kube-system` namespace UID) confirmed out-of-band | Platform/cluster owner | kubeconfig; `-Context`, `-ExpectServer`, `-ExpectClusterUid` |
| 2 | Approved registry + project, push rights, immutable release tag | Registry owner | `image.*`, `web.image.*`; optional `traceguard-registry` pull Secret |
| 3 | Kafka bootstrap `host:port` (TLS), SASL mechanism, username/password, CA bundle if not publicly trusted; topics created in advance: `otlp_spans` (**one** partition), `traceguard.risk`, `traceguard.alerts`, `traceguard.dlq`, each with `max.message.bytes >= 10485760` | Kafka administrator | `kafka.*`; Secrets `traceguard-kafka`, `traceguard-kafka-ca` |
| 4 | PostgreSQL URL with `sslmode=verify-full` (or `verify-ca`), database and user for the agent | Database administrator | Secret `traceguard-postgres` (key `url`) |
| 5 | OIDC issuer (https), audience/client id, roles claim and group-to-role mapping | Identity-provider administrator | `auth.oidc.*` |
| 6 | Production hostname and DNS record to the ingress; an ingress controller; a TLS certificate+key or a cert-manager ClusterIssuer | DNS / ingress owner | `ingress.*`, `corsOrigins`; Secret `traceguard-tls` |
| 7 | Written approval for the exact registry, tag and target cluster | Service owner | before steps 4 and 6 below |

None of these may be pasted into chat or committed. Credentials go only into the interactive
prompts of the Secret helper; public configuration goes only into the Git-ignored
`deploy/helm/traceguard/values-prod.yaml`.

## Procedure

Each step lists what it changes. Steps 4 and 6 must not run before item 7.

### 1. Values (local file only)

`deploy/helm/traceguard/values-prod.yaml` already exists (Git-ignored) and mirrors
`values-prod.example.yaml`. Replace each `__REPLACE_ME__` value with the approved public
configuration. Leave credentials out: the file only names Secrets. The chart refuses to render
prod while a checked value still holds `__REPLACE_ME__`, or with: auth other than OIDC, an
`http://` issuer or CORS origin, Kafka without SSL/SASL_SSL or with `allowPlaintext: true`, no
TLS ingress, `agent.rbac.allowActions: true`, `localDevelopment: true` or `pullPolicy: Never`.

### 2. Verify the target (read-only)

```powershell
$ctx    = '<production-context>'           # from item 1
$server = '<api-server-url-confirmed-out-of-band>'
kubectl config get-contexts
kubectl config view --minify --context $ctx -o jsonpath='{.clusters[0].cluster.server}'   # must equal $server
kubectl --context $ctx get namespace kube-system -o jsonpath='{.metadata.uid}'           # compare with the owner's UID
```

Stop if the server is a kind/localhost/loopback address or differs from what the owner confirmed.

### 3. Readiness gate (read-only)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\prod-readiness.ps1 `
  -Context $ctx -ExpectServer $server [-ExpectClusterUid '<uid>'] [-Namespace traceguard-prod]
```

Exit codes: `0` = `PREFLIGHT PASSED`, `1` = `PRODUCTION DEPLOYMENT: BLOCKED` (every blocker is
listed), `2` = the checker could not run. It never changes anything and never prints Secret
values (Secrets are read only through a template that lists type and key names). It checks:

1. the context exists, is not local (kind-, docker-desktop, minikube, ... or a loopback server),
   its server equals `-ExpectServer` (and the UID, if given); only then is the cluster contacted;
2. the values file is Git-ignored and untracked, holds no `__REPLACE_ME__` value and nothing that
   looks like a credential (only line numbers and rule names are reported);
3. `helm template` succeeds, the render is `TG_ENV=prod`, has no agent action RBAC, and a render
   with `agent.rbac.allowActions=true` is refused;
4. every image has an explicit registry host, a pinned tag or digest, no `Never` pull policy, and
   exists in its registry (`docker buildx imagetools inspect`);
5. every Secret the render references exists with the right type and keys;
6. OIDC over https (its discovery document's `issuer` must match), encrypted Kafka, TLS ingress,
   https CORS, DNS for the host (Kafka reachability is a warning only: the workstation may not
   share the cluster network);
7. a reminder of the Kafka topic requirements, which it cannot verify without credentials.

`-SkipNetwork` skips the registry, DNS and OIDC lookups and therefore always blocks: use it only
to test the values file. A passing gate is a precondition for an approved deployment, not
evidence that the release is healthy.

### 4. Secrets (writes to the cluster; needs approval)

From an interactive PowerShell console:

```powershell
# First, without changing anything: validates inputs and prints only names, types and keys.
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\provision-prod-secrets.ps1 `
  -Context $ctx -ExpectedServer $server -Namespace traceguard-prod -DryRun
# Then for real:
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\provision-prod-secrets.ps1 `
  -Context $ctx -ExpectedServer $server -Namespace traceguard-prod
```

The helper refuses local clusters and a server that differs from `-ExpectedServer`, shows the
target and the Secrets it will create, then requires the exact context name and `yes`. Values are
read with hidden prompts into a temp directory only the current user can access, piped through
`kubectl create secret --dry-run=client` into `kubectl apply --server-side -f -` (no manifest on
disk, no `last-applied-configuration` copy), and every temp file is zeroed and deleted. It
rejects a PostgreSQL URL without `sslmode=verify-full`/`verify-ca` and non-PEM CA/TLS files.
Tested here only offline (`tests/powershell/Test-ProvisionSecrets.ps1`) and by its refusal of the
local kind context; the real apply path has never run against a cluster.

Optional Secrets the helper does not create (only if those features are enabled): the Anthropic
key (`agent.llm.existingSecret`, key `anthropic-api-key`), a static OIDC JWKS
(`auth.oidc.jwksFile.existingSecret`), the oauth2-proxy Secret (`client-id`, `client-secret`,
`cookie-secret`). Create them from files with user-only access via
`kubectl create secret generic ... --from-file=... --dry-run=client -o yaml | kubectl apply --server-side -f -`,
never `--from-literal`.

### 5. Images (pushes to a registry; needs approval of registry, project and tag)

```powershell
$registry = '<approved-registry-host>/<project>'
$version  = '<immutable-release-tag>'
$revision = git rev-parse --short HEAD
docker build --pull --build-arg VERSION=$version --build-arg REVISION=$revision -t "$registry/traceguard:$version" -f Dockerfile .
docker build --pull --build-arg VERSION=$version --build-arg REVISION=$revision -t "$registry/traceguard-web:$version" -f web/Dockerfile web
docker login '<approved-registry-host>'      # interactive; never --password on the command line
docker push "$registry/traceguard:$version"
docker push "$registry/traceguard-web:$version"
```

Put the same references (or their `sha256:` digests) into `values-prod.yaml`, then rerun step 3.

### 6. Install (writes to the cluster; needs approval)

Only after step 3 exits `0` on the final values:

```powershell
helm upgrade --install traceguard deploy/helm/traceguard `
  --kube-context $ctx --namespace traceguard-prod --create-namespace `
  --values deploy/helm/traceguard/values-prod.yaml --wait --timeout 15m
```

The migration hook Job runs first; if it fails, the release fails. Rollback:
`helm rollback traceguard <revision> --kube-context $ctx -n traceguard-prod --wait`.

TLS and ingress: install an ingress controller (the chart's NetworkPolicy expects it in the
`ingress-nginx` namespace; change `networkPolicy.ingressControllerNamespaceSelector` otherwise),
point DNS at it, and either create `traceguard-tls` (step 4) or set
`ingress.certManagerClusterIssuer` so cert-manager issues it.

### 7. Production smoke tests (not yet run: there is no production deployment)

Every check must pass against the verified production release before it is called healthy.

```powershell
$ns = 'traceguard-prod'
helm --kube-context $ctx -n $ns status traceguard                     # STATUS: deployed
foreach ($d in 'api','predictor','agent','web','otel-collector') {
  kubectl --context $ctx -n $ns rollout status "deployment/traceguard-$d" --timeout=5m }
kubectl --context $ctx -n $ns get pods                               # all Ready, no restart loops
$pf = Start-Process kubectl -PassThru -WindowStyle Hidden -ArgumentList `
  '--context',$ctx,'-n',$ns,'port-forward','svc/traceguard-api','18000:8000'
$pfa = Start-Process kubectl -PassThru -WindowStyle Hidden -ArgumentList `
  '--context',$ctx,'-n',$ns,'port-forward','svc/traceguard-agent','18001:8001'
Start-Sleep 3
curl.exe -fsS http://127.0.0.1:18000/readyz   # ready:true, checks.model:true, checks.kafka_connected:true
curl.exe -fsS http://127.0.0.1:18001/readyz   # ready:true, db:true, migrations:true, kafka_connected:true
Stop-Process -Id $pf.Id, $pfa.Id
curl.exe -fsS https://<production-domain>/healthz                     # trusted TLS, gateway up
curl.exe -s -o NUL -w "%{http_code}`n" https://<production-domain>/api/health   # 401 without a token
# With a real viewer token from the IdP (do not paste it into chat or files):
curl.exe -fsS -H "Authorization: Bearer $env:TG_TOKEN" https://<production-domain>/api/health
# Agent actions must stay disabled: "no" for every namespace in agent.kube.actionNamespaces.
kubectl --context $ctx -n default auth can-i patch deployments --as="system:serviceaccount:${ns}:traceguard-agent"
kubectl --context $ctx -n $ns get events --sort-by=.lastTimestamp
```

A non-2xx readiness response is a failed deployment to investigate, not a partial success.
Load, failover, backup/restore and the predictor scaling limit are separate gates
(see [PRODUCTION_READINESS.md](../PRODUCTION_READINESS.md) and
[SCALABILITY_PLAN.md](../SCALABILITY_PLAN.md)).

## Known release blockers from the image scans (observed 2026-12-21, Trivy 0.77.0)

On `main` the CI image job fails its HIGH/CRITICAL gate on the dashboard image, deliberately: do
not publish a release image until it is cleared. A fix is prepared on the branch
`fix/dashboard-nginx-alpine-security` and awaits the owner's approval.

| Image | Finding | State |
| --- | --- | --- |
| `traceguard-web` | `nginx 1.30.6-r1` (4 CRITICAL, 2 HIGH: CVE-2026-113425, -121810, -123007, -123633, -123634, -118899) | **Open on `main`; fix on the branch above.** nginx.org's security advisories list all six as "Not vulnerable: 1.31.9+, 1.30.7+". No official `nginxinc/nginx-unprivileged` image with nginx 1.30.7+ is published yet. The branch installs Alpine 3.24 main's `nginx 1.30.9-r0` instead (evidence below). |
| `traceguard-api` | Was `kubectl v1.33.13` (28 HIGH findings in Go stdlib, `golang.org/x/net`, `x/text`) | **Cleared by removing kubectl from the image** (scan exit 0, no findings). Newer kubectl 1.34/1.35 still carried the same findings, so a version bump did not help. Cost: see "Agent without kubectl" below. |

### Agent without kubectl

The backend image no longer contains kubectl. The incident agent still runs, but four read-only
evidence tools and the approved actions depend on it and now report
`KubectlNotInstalled: kubectl ... is not installed in this image` (recorded in the audit log;
no evidence is cited for them):

| Unavailable | Used for |
| --- | --- |
| `search_logs` | searching a service's recent pod logs |
| `list_recent_deploys` | deploy/rollout correlation (ReplicaSets) |
| `list_config_changes` | recent ConfigMap changes |
| `k8s_describe` | deployment and pod state (restarts, last termination) |
| approved `scale` / `rollout undo` | recorded as `failed` with the same message; production keeps `agent.rbac.allowActions=false` anyway |

Still available: risk and root-cause ranking, Prometheus, Jaeger, runbooks and ownership tools.
Briefs will therefore lack deploy/config/log evidence until kubectl is restored or these five
paths are reimplemented against the Kubernetes API with the agent's read-only service account.
The chart's read-only RBAC and `TG_KUBECTL` are left in place for that.

### Dashboard nginx: evidence for the Alpine package (2026-12-21)

| Source | What it shows |
| --- | --- |
| nginx.org security advisories | each of the six CVEs: "Not vulnerable: 1.31.9+, 1.30.7+" |
| Alpine security tracker (secdb, v3.24 main) | nginx: all six fixed in `1.30.7-r0` |
| Alpine APKBUILD (aports `3.24-stable`, `main/nginx`) | `pkgver=1.30.9 pkgrel=0`; source `nginx.org/download/nginx-1.30.9.tar.gz`; same six CVEs under its `1.30.7-r0` secfixes |
| nginx.org tarball | SHA-512 identical to the APKBUILD's; `.asc` is a good signature by key `4338 7825 DDB1 BB97 EC36 BA5D 007C 8D7C 15D8 7369` (nginx.org/keys/arut.key) |
| Alpine package index | `nginx 1.30.9-r0`; index signed by `alpine-devel@lists.alpinelinux.org-6165ee59`, a key the base image already trusts |

So these are upstream fixes in an unmodified upstream release, not Alpine backports. The only
core patch Alpine applies is `no-werror.patch`, which drops `-Werror` from the compiler flags.

Correction: an earlier version of this section said the upstream fix was 1.31.9 and that
"1.30.7-r0" was only an Alpine revision. Both were wrong. The changelog I read has no 1.30.x
entries, but the advisories page lists 1.30.7 as fixed. `scripts/ci/check_nginx_patch.py` now
reads the advisories page instead.

What changes in the image (branch `fix/dashboard-nginx-alpine-security`):
- nginx comes from Alpine's own build instead of nginx.org's Alpine package. The compiled-in
  defaults differ (`--prefix=/var/lib/nginx` instead of `/etc/nginx`), but apk keeps the image's
  unprivileged `nginx.conf`, so the pid, temp paths and logs stay as before. The command adds
  `-e /var/log/nginx/error.log` so the non-root user does not hit a startup `[alert]` from the new
  compiled-in error log path.
- The four nginx.org dynamic modules (`geoip`, `image-filter`, `njs`, `xslt`) are removed: they
  are 1.30.6 builds that block the upgrade, and neither the base config nor TraceGuard's config
  loads any of them.
- The version is pinned (`nginx=1.30.9-r0`), and the build fails if the installed nginx is not
  1.30.9. When Alpine publishes a newer revision, rerun the check and update the pin.

Re-check at any time:
`python scripts/ci/check_nginx_patch.py --alpine` (Alpine package) or
`python scripts/ci/check_nginx_patch.py --trivy-container aquasec/trivy:0.77.0` (official image;
`PATCH NOT AVAILABLE` today). When an official image passes, switch back to it.

A clean Trivy result alone is not proof of a fix: Trivy reports no nginx CVE for 1.31.7, which the
advisories list as vulnerable. The check script therefore requires the advisory version as well.

Already mitigated: the web Dockerfile now runs `apk upgrade`, which cleared the busybox, openssl,
zlib, curl, libxml2, expat and musl findings. The Trivy secret scan reported masked placeholder
text inside the anthropic SDK as a GCP key; CI skips that one package directory
(`skip-dirs` in `ci.yml`); gitleaks over the full Git history found nothing.

## Validation that runs without production access

These run in CI (`.github/workflows/ci.yml`, which never pushes or deploys) and locally:

| Check | Local command |
| --- | --- |
| Lint + tests | `.venv\Scripts\python -m ruff check .` and `.venv\Scripts\python -m pytest -q` |
| Chart guards, schema, kubeconform | `& "C:\Program Files\Git\bin\bash.exe" scripts/ci/helm-checks.sh` |
| PowerShell helper tests | `powershell -NoProfile -ExecutionPolicy Bypass -File tests\powershell\Test-ProvisionSecrets.ps1` |
| Shell scripts | `bash -n` and ShellCheck (`koalaman/shellcheck` image) on `scripts/*.sh scripts/ci/*.sh` |
| Images | `docker build` of both images, Trivy HIGH/CRITICAL vulnerability and secret scans |
| Repository secrets | gitleaks |
