#!/usr/bin/env bash
# Helm chart checks, run the same way locally (Git Bash, from the repo root) and in CI:
#   bash scripts/ci/helm-checks.sh
# Lints and renders deploy/helm/traceguard for prod (with .invalid example endpoints) and for
# staging (values-local.yaml and values-staging.example.yaml), asserts that every prod guard fails with its exact message, checks
# the values schema, and validates the rendered manifests with kubeconform.
# Needs helm and kubeconform on PATH. Takes no secrets, talks to no cluster, deploys nothing.
# kubeconform downloads schemas (Kubernetes + the datreeio CRD catalog), so it needs network.
set -euo pipefail

cd "$(dirname "$0")/../.."
CHART=deploy/helm/traceguard
PROD_EXAMPLE=$CHART/values-prod.example.yaml
LOCAL_VALUES=$CHART/values-local.yaml
STAGING_EXAMPLE=$CHART/values-staging.example.yaml
K8S_VERSION=1.30.0
CRD_SCHEMAS='https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
SCHEMA_ERROR="values don't meet the specifications of the schema"

for tool in helm kubeconform; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "ERROR: $tool is not on PATH (CI installs helm v3.16.4 and kubeconform 0.6.7)" >&2
    exit 1
  fi
done

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

step() { printf '\n== %s\n' "$1"; }
die() { echo "FAIL: $1" >&2; exit 1; }

# expect_fail <name> <expected message> <helm template args...>
# The render must fail AND the output must contain the exact expected message.
expect_fail() {
  local name=$1 message=$2
  shift 2
  local out="$tmp/$name.out"
  if helm template traceguard "$CHART" "$@" >"$out" 2>&1; then
    die "$name: the render unexpectedly succeeded"
  fi
  if ! grep -qF -- "$message" "$out"; then
    echo "--- helm output for $name:" >&2
    cat "$out" >&2
    die "$name: the render failed, but not with: $message"
  fi
  echo "ok: $name -> $message"
}

# validate <rendered file>: Kubernetes schemas plus the CRD catalog, no missing schemas allowed.
validate() {
  kubeconform -strict -summary -kubernetes-version "$K8S_VERSION" \
    -schema-location default -schema-location "$CRD_SCHEMAS" "$1"
}

# Example production overrides: only .invalid endpoints and names of Secrets, never secret values.
tag="ci-${GITHUB_SHA:-local}"
prod=(
  --values "$PROD_EXAMPLE"
  --set-string image.repository=registry.invalid/traceguard
  --set-string "image.tag=$tag"
  --set-string web.image.repository=registry.invalid/traceguard-web
  --set-string "web.image.tag=$tag"
  --set-string kafka.bootstrap=kafka.invalid:9093
  --set-string kafka.sasl.existingSecret=traceguard-kafka
  --set-string auth.oidc.issuer=https://idp.invalid/realms/traceguard
  --set-string auth.oidc.audience=traceguard
  --set-string corsOrigins=https://traceguard.invalid
  --set-string agent.database.existingSecret=traceguard-postgres
  --set-string ingress.host=traceguard.invalid
)

step "prod: lint"
helm lint "$CHART" "${prod[@]}"

step "prod: guards fail with their exact messages"
expect_fail placeholders "still contains the production placeholder" --values "$PROD_EXAMPLE"
expect_fail agent-actions "agent.rbac.allowActions must be false in prod" \
  "${prod[@]}" --set agent.rbac.allowActions=true
expect_fail kafka-plaintext "kafka.allowPlaintext must be false in prod" \
  "${prod[@]}" --set kafka.allowPlaintext=true
expect_fail kafka-protocol "kafka.securityProtocol must be SSL or SASL_SSL in prod" \
  "${prod[@]}" --set kafka.securityProtocol=SASL_PLAINTEXT
expect_fail oidc-http "auth.oidc.issuer must be an https:// URL in prod" \
  "${prod[@]}" --set-string auth.oidc.issuer=http://idp.invalid/x
expect_fail oidc-bare-https "auth.oidc.issuer must be an https:// URL in prod" \
  "${prod[@]}" --set-string auth.oidc.issuer=https://
expect_fail authproxy-http "authProxy.oidcIssuerUrl must be an https:// URL in prod" \
  "${prod[@]}" --set authProxy.enabled=true --set-string authProxy.existingSecret=traceguard-oauth2 \
  --set-string authProxy.oidcIssuerUrl=http://idp.invalid/x
expect_fail cors-http "corsOrigins must list https:// origins only in prod" \
  "${prod[@]}" --set-string corsOrigins=http://traceguard.invalid
expect_fail no-ingress "ingress.enabled must be true in prod; terminate HTTPS at the configured ingress" \
  "${prod[@]}" --set ingress.enabled=false

step "schema: unknown keys and wrong types fail"
expect_fail schema-typo "$SCHEMA_ERROR" "${prod[@]}" --set ingres.enabled=true
expect_fail schema-type "$SCHEMA_ERROR" "${prod[@]}" --set-string api.replicaCount=abc

step "prod: render and regression checks"
rendered="$tmp/prod.yaml"
helm template traceguard "$CHART" "${prod[@]}" >"$rendered"
if grep -q "traceguard-agent-actions" "$rendered"; then
  die "agent action RBAC must remain disabled in prod"
fi
# Regression: Helm renders large YAML integers as floats ("1e+06"), which the services
# reject (TG_MAX_BODY_BYTES must be an integer).
if grep -E 'value: "[0-9.]+e[+-][0-9]+"' "$rendered"; then
  die "a numeric value rendered in scientific notation"
fi
# Regression: the web gateway config must replace the image's nginx template, because
# the image only includes the config rendered from that template.
grep -qF "mountPath: /etc/nginx/templates/default.conf.template" "$rendered" \
  || die "the web gateway must mount /etc/nginx/templates/default.conf.template"
echo "ok: prod render regression checks"

step "prod: kubeconform"
validate "$rendered"

step "prod with monitoring.prometheusOperator=true: render and kubeconform"
rendered_operator="$tmp/prod-operator.yaml"
helm template traceguard "$CHART" "${prod[@]}" --set monitoring.prometheusOperator=true \
  >"$rendered_operator"
grep -qF "kind: ServiceMonitor" "$rendered_operator" || die "no ServiceMonitor rendered"
grep -qF "kind: PrometheusRule" "$rendered_operator" || die "no PrometheusRule rendered"
validate "$rendered_operator"

step "staging (values-local.yaml): lint, render, kubeconform"
helm lint "$CHART" --values "$LOCAL_VALUES"
rendered_local="$tmp/local.yaml"
helm template traceguard "$CHART" --values "$LOCAL_VALUES" >"$rendered_local"
validate "$rendered_local"

step "staging example (values-staging.example.yaml): lint, render, kubeconform"
# The checked-in staging example with .invalid endpoints, so it cannot drift unnoticed.
staging=(
  --values "$STAGING_EXAMPLE"
  --set-string image.repository=registry.invalid/traceguard
  --set-string "image.tag=$tag"
  --set-string web.image.repository=registry.invalid/traceguard-web
  --set-string "web.image.tag=$tag"
  --set-string kafka.bootstrap=kafka.invalid:9093
  --set-string auth.oidc.issuer=https://idp.invalid/realms/traceguard
  --set-string corsOrigins=https://traceguard-staging.invalid
  --set-string ingress.host=traceguard-staging.invalid
)
helm lint "$CHART" "${staging[@]}"
rendered_staging="$tmp/staging.yaml"
helm template traceguard "$CHART" "${staging[@]}" >"$rendered_staging"
grep -qF 'value: "staging"' "$rendered_staging" || die "the staging example did not render environment staging"
validate "$rendered_staging"

step "values-local.yaml is refused for prod"
# ...even with an ingress added: the localDevelopment marker is what must refuse it,
# and without the marker the locally loaded images (pullPolicy Never) still do.
local_prod=(--values "$LOCAL_VALUES" --set environment=prod
            --set ingress.enabled=true --set-string ingress.host=traceguard.invalid)
expect_fail local-in-prod "localDevelopment values (values-local.yaml) must never be used in prod" \
  "${local_prod[@]}"
expect_fail pull-never-in-prod "pullPolicy Never (locally loaded images) is not allowed in prod" \
  "${local_prod[@]}" --set localDevelopment=false

step "numbers: a fraction is kept, a non-number fails the render"
helm template traceguard "$CHART" --values "$LOCAL_VALUES" \
  --set predictor.pipelineStallSeconds=2.5 >"$tmp/stall.yaml"
stall=$(grep -A1 TG_PIPELINE_STALL_S "$tmp/stall.yaml" || true)
grep -qF '"2.5"' <<<"$stall" \
  || die "predictor.pipelineStallSeconds=2.5 did not render as \"2.5\""
echo "ok: a fraction is kept"
# The values schema rejects a non-number first...
expect_fail poolmax-schema "$SCHEMA_ERROR" \
  --values "$LOCAL_VALUES" --set-string agent.database.poolMax=abc
# ...and the template's own numeric guard (traceguard.num) still holds without the schema.
expect_fail poolmax-template "agent.database.poolMax must be a number" \
  --values "$LOCAL_VALUES" --set-string agent.database.poolMax=abc --skip-schema-validation

printf '\nAll helm checks passed.\n'
