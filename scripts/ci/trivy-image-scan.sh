#!/usr/bin/env bash
# Scan one local image for HIGH/CRITICAL OS and library vulnerabilities plus secrets.
#   bash scripts/ci/trivy-image-scan.sh IMAGE [SKIP_DIR]
#
# Thresholds are fixed here and never relaxed: HIGH and CRITICAL only, unfixed findings ignored,
# exit code 1 on any finding. SKIP_DIR is optional and exists only for the one known false
# positive (see the call site in .github/workflows/ci.yml); it is passed to --skip-dirs as-is.
set -euo pipefail

image="${1:?usage: trivy-image-scan.sh IMAGE [SKIP_DIR]}"
skip_dir="${2:-}"

if ! command -v trivy >/dev/null 2>&1; then
  echo "trivy-image-scan: trivy is not on PATH (run scripts/ci/install-trivy.sh first)" >&2
  exit 2
fi

args=(
  image
  --scanners "vuln,secret"
  --pkg-types "os,library"
  --severity "HIGH,CRITICAL"
  --ignore-unfixed
  --exit-code 1
  --format table
)
if [ -n "$skip_dir" ]; then
  args+=(--skip-dirs "$skip_dir")
fi

echo "trivy ${args[*]} $image"
exec trivy "${args[@]}" "$image"
