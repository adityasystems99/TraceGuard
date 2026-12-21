#!/usr/bin/env bash
# Bring up the whole TraceGuard system: kind cluster + app + collector + chaos + data plane + API.
source "$(dirname "$0")/common.sh"
for t in docker kind kubectl helm; do need $t; done
cd "$ROOT" || exit 1

if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  log "creating kind cluster $CLUSTER"
  kind create cluster --config deploy/kind/kind-config.yaml
fi

log "starting data plane (Kafka, Jaeger, Prometheus, Grafana, TraceGuard API)"
docker compose -f deploy/compose.yaml up -d --build

log "deploying OpenTelemetry Collector"
$K apply -f deploy/k8s/otel-collector.yaml

log "installing Chaos Mesh (fault injection)"
helm repo add chaos-mesh https://charts.chaos-mesh.org >/dev/null 2>&1 || true
helm repo update chaos-mesh >/dev/null
helm upgrade --install chaos-mesh chaos-mesh/chaos-mesh --version 2.8.10 \
  --kube-context "$CTX" -n chaos-mesh --create-namespace \
  --set chaosDaemon.runtime=containerd \
  --set chaosDaemon.socketPath=/run/containerd/containerd.sock \
  --set dashboard.create=false --set controllerManager.replicaCount=1 \
  --set dnsServer.create=false --wait --timeout 8m >/dev/null

log "deploying Online Boutique (tracing on, 30 simulated users)"
$K apply -k deploy/k8s/boutique >/dev/null
log "waiting for all pods to be ready (first run pulls images; can take ~10 min)"
$K wait --for=condition=Available deployment --all -n default --timeout=900s >/dev/null

log "waiting for the TraceGuard API"
for _ in $(seq 1 60); do
  curl -sf localhost:8000/health >/dev/null && break; sleep 5
done
curl -sf localhost:8000/health >/dev/null || { echo "API did not become healthy"; exit 1; }

cat <<MSG

  TraceGuard is up.
    Shop (Online Boutique) http://localhost:18080
    Grafana dashboard      http://localhost:3000/d/traceguard
    Jaeger traces          http://localhost:16686
    TraceGuard API         http://localhost:8000/health  /predict  /metrics
  The model needs ~3 minutes of live windows before its first prediction.
  Next: make demo
MSG
