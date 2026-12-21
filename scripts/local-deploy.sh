#!/usr/bin/env bash
# LOCAL DEVELOPMENT ONLY: deploy TraceGuard to the kind cluster `traceguard`.
# Refuses to run against any other cluster. No production credential is read or created.
set -euo pipefail
cd "$(dirname "$0")/.."

CTX=kind-traceguard
NS=traceguard
PY=${PY:-.venv/Scripts/python}
[ -x "$PY" ] || PY=python

# --- 1. verify the target is the local kind cluster, nothing else ---
[ "$(kubectl config get-contexts "$CTX" -o name 2>/dev/null)" = "$CTX" ] || { echo "context $CTX missing"; exit 1; }
cluster=$(kubectl config view -o jsonpath="{.contexts[?(@.name=='$CTX')].context.cluster}")
server=$(kubectl config view -o jsonpath="{.clusters[?(@.name=='$cluster')].cluster.server}")
case "$server" in https://127.0.0.1:*|https://localhost:*) ;; *) echo "refusing: $CTX API server is $server, not loopback"; exit 1;; esac
node=$(kubectl --context "$CTX" get nodes -o jsonpath='{.items[0].metadata.name}')
[ "$node" = "traceguard-control-plane" ] || { echo "refusing: unexpected node $node"; exit 1; }
echo "target: $CTX ($server, node $node)"

# --- 2. load locally built images into kind (pullPolicy Never) ---
for img in traceguard-api:local traceguard-web:local; do
  docker image inspect "$img" >/dev/null 2>&1 || { echo "missing image $img: build it first (docs/DEPLOYMENT.md)"; exit 1; }
done
# Only our own images are loaded; kafka/postgres/otel are pulled by the cluster (kind load fails on
# multi-arch Docker Desktop images: "content digest not found").
for img in traceguard-api:local traceguard-web:local; do
  echo "kind load $img"; kind load docker-image "$img" --name traceguard
done

# --- 3. namespaces and secrets (generated here; never committed) ---
kubectl --context "$CTX" create namespace "$NS" --dry-run=client -o yaml | kubectl --context "$CTX" apply -f -
kubectl --context "$CTX" create namespace traceguard-deps --dry-run=client -o yaml | kubectl --context "$CTX" apply -f -
# The cluster Secret is the source of truth for the dev Postgres password: PostgreSQL only applies
# POSTGRES_PASSWORD when it initialises an empty data directory.
mkdir -p .local
if ! kubectl --context "$CTX" -n traceguard-deps get secret postgres-auth >/dev/null 2>&1; then
  "$PY" -c "import secrets; print(secrets.token_urlsafe(24), end='')" > .local/pgpass
  kubectl --context "$CTX" -n traceguard-deps create secret generic postgres-auth --from-file=password=.local/pgpass
  rm -f .local/pgpass
  # a running Postgres keeps its old password: restart it on a fresh data directory (dev data only)
  kubectl --context "$CTX" -n traceguard-deps delete pod postgres-0 --ignore-not-found --wait=false
fi
pw=$(kubectl --context "$CTX" -n traceguard-deps get secret postgres-auth -o jsonpath='{.data.password}' | base64 -d)
printf 'postgresql://traceguard:%s@postgres.traceguard-deps.svc.cluster.local:5432/traceguard' "$pw" > .local/pgurl
unset pw
kubectl --context "$CTX" -n traceguard-deps delete job kafka-topics --ignore-not-found   # re-run it every time
kubectl --context "$CTX" apply -f deploy/local/deps.yaml
"$PY" scripts/local_oidc.py gen
kubectl --context "$CTX" -n "$NS" create secret generic traceguard-postgres \
  --from-file=url=.local/pgurl --dry-run=client -o yaml | kubectl --context "$CTX" apply -f -
kubectl --context "$CTX" -n "$NS" create secret generic traceguard-oidc-jwks \
  --from-file=jwks.json=.local/jwks.json --dry-run=client -o yaml | kubectl --context "$CTX" apply -f -

# --- 4. wait for the dev dependencies ---
kubectl --context "$CTX" -n traceguard-deps rollout status statefulset/kafka --timeout=5m
kubectl --context "$CTX" -n traceguard-deps rollout status statefulset/postgres --timeout=5m
kubectl --context "$CTX" -n traceguard-deps wait --for=condition=complete job/kafka-topics --timeout=5m

# --- 5. install the chart ---
helm lint deploy/helm/traceguard -f deploy/helm/traceguard/values-local.yaml
# The tags stay "local", so the image IDs go into pod annotations: a rebuilt image rolls the pods.
api_id=$(docker image inspect traceguard-api:local --format '{{.Id}}' | cut -c8-19)
web_id=$(docker image inspect traceguard-web:local --format '{{.Id}}' | cut -c8-19)
helm upgrade --install traceguard deploy/helm/traceguard \
  --kube-context "$CTX" -n "$NS" --create-namespace \
  -f deploy/helm/traceguard/values-local.yaml \
  --set-string api.podAnnotations.local-image-id="$api_id" \
  --set-string predictor.podAnnotations.local-image-id="$api_id" \
  --set-string agent.podAnnotations.local-image-id="$api_id" \
  --set-string web.podAnnotations.local-image-id="$web_id" \
  --wait --timeout 10m
