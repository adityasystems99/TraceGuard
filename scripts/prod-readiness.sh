#!/usr/bin/env bash
# READ-ONLY production readiness gate. Changes nothing, pushes nothing, deploys nothing, prints
# no secret values. Exit 0 only when every external input exists; otherwise prints BLOCKED.
#   bash scripts/prod-readiness.sh [<production-kube-context>]
set -u
cd "$(dirname "$0")/.."
VALUES=${TG_PROD_VALUES:-deploy/helm/traceguard/values-prod.yaml}
CTX=${1:-}
blocked=0
ok()   { printf '  [ ok ] %s\n' "$1"; }
bad()  { printf '  [BLOCKED] %s\n' "$1"; blocked=1; }

echo "1. Cluster"
if [ -z "$CTX" ]; then bad "no production context given (contexts in kubeconfig: $(kubectl config get-contexts -o name | tr '\n' ' '))"
else
  server=$(kubectl config view -o jsonpath="{.clusters[?(@.name=='$(kubectl config view -o jsonpath="{.contexts[?(@.name=='$CTX')].context.cluster}")')].cluster.server}")
  case "$CTX$server" in *kind-*|*127.0.0.1*|*localhost*) bad "$CTX ($server) is a local cluster, not production";;
    *) kubectl --context "$CTX" get nodes >/dev/null 2>&1 && ok "$CTX reachable ($server); a human must still confirm it is production" || bad "$CTX unreachable";; esac
fi
echo "2. Private values file ($VALUES, Git-ignored)"
if [ ! -f "$VALUES" ]; then bad "missing"
else
  n=$(grep -c "__REPLACE_ME__" "$VALUES"); [ "$n" -eq 0 ] && ok "no placeholders" || bad "$n placeholder lines left (registry, tags, OIDC issuer/audience, CORS origin, Kafka bootstrap, domain)"
  git check-ignore -q "$VALUES" && ok "ignored by Git" || bad "NOT ignored by Git"
fi
echo "3. Chart renders for production values"
RENDER=$(mktemp); trap 'rm -f "$RENDER" "$RENDER.err"' EXIT
if [ -f "$VALUES" ] && helm template traceguard deploy/helm/traceguard -f "$VALUES" >"$RENDER" 2>"$RENDER.err"; then
  ok "helm template passes"
  # the effective value, not a text match: the action Role exists only when allowActions is true
  grep -q "traceguard-agent-actions" "$RENDER" && bad "agent action RBAC would be created (allowActions must be false)" \
    || ok "agent action RBAC disabled in the rendered chart"
else bad "helm template fails: $(grep -o 'Error.*' "$RENDER.err" 2>/dev/null | head -1 | cut -c1-160)"; fi
echo "4. Required Secrets in the target namespace (names only)"
NS=${TG_PROD_NAMESPACE:-traceguard-prod}
# Names come from the values file (merged over the chart defaults), so a renamed Secret is checked too.
secrets=$("${PY:-.venv/Scripts/python}" - "$VALUES" <<'PYEOF' 2>/dev/null
import sys, yaml
base = yaml.safe_load(open("deploy/helm/traceguard/values.yaml")) or {}
try:
    over = yaml.safe_load(open(sys.argv[1])) or {}
except OSError:
    over = {}
def merge(a, b):
    for k, v in b.items():
        a[k] = merge(a.get(k) or {}, v) if isinstance(v, dict) and isinstance(a.get(k), dict) else v
    return a
v = merge(base, over)
g = lambda *path: (lambda d: [d := (d or {}).get(p) for p in path][-1])(v)
names = [g("agent", "database", "existingSecret") if g("agent", "enabled") else None,
         g("auth", "oidc", "jwksFile", "existingSecret"),
         g("agent", "llm", "existingSecret"),
         g("authProxy", "existingSecret") if g("authProxy", "enabled") else None]
if g("kafka", "securityProtocol") in ("SASL_SSL", "SASL_PLAINTEXT"):
    names.append(g("kafka", "sasl", "existingSecret"))
if g("kafka", "securityProtocol") in ("SSL", "SASL_SSL"):
    names.append(g("kafka", "tls", "existingSecret"))
if g("ingress", "enabled") and g("ingress", "tls", "enabled") and not g("ingress", "certManagerClusterIssuer"):
    names.append(g("ingress", "tls", "secretName") or "traceguard-tls")
names += [s.get("name") for s in (v.get("imagePullSecrets") or [])]
print(" ".join(sorted({n for n in names if n and "__REPLACE_ME__" not in str(n)})))
PYEOF
)
if [ -z "$CTX" ]; then bad "skipped (no context); required by the values file: ${secrets:-unknown}"
else
  for s in $secrets; do
    kubectl --context "$CTX" -n "$NS" get secret "$s" >/dev/null 2>&1 && ok "secret $s" || bad "secret $s missing in $NS"
  done
fi
echo "5. Registry"
hosts=$(docker-credential-desktop list 2>/dev/null | grep -o 'https\?://[^"]*' | grep -v -E 'access-token|refresh-token' | tr '\n' ' ')
echo "  Docker credential store lists: ${hosts:-nothing} (these are personal logins; none is an approved TraceGuard registry)"
echo "  An approved registry/project and its owner's go-ahead are still required before any push."
echo
[ $blocked -eq 0 ] && echo "READY (still needs explicit human authorization before push/deploy)" || echo "PRODUCTION DEPLOYMENT: BLOCKED"
exit $blocked
