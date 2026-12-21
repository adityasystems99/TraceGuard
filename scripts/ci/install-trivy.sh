#!/usr/bin/env bash
# Install the official Trivy CLI release, pinned by version AND SHA-256, into a directory.
#   bash scripts/ci/install-trivy.sh [DEST_DIR]        (default: .tools/bin)
#
# Why not a GitHub Action: aquasecurity/trivy-action wraps aquasecurity/setup-trivy, which pins
# a version that no longer exists, so the images job failed before scanning anything. Installing
# the release binary directly removes that dependency and makes the scanner version explicit.
# The hash below is the one the release publishes in trivy_<version>_checksums.txt; a different
# download fails here instead of running. Bump both values together after checking the release.
set -euo pipefail

TRIVY_VERSION=0.77.0
TRIVY_SHA256=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6

dest="${1:-.tools/bin}"
arch="$(uname -m)"
if [ "$arch" != "x86_64" ]; then
  echo "install-trivy: only the Linux 64-bit release is pinned here (this machine: $arch)" >&2
  exit 1
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
url="https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz"

curl -fsSL --retry 3 --retry-delay 5 -o "$tmp/trivy.tar.gz" "$url"
echo "${TRIVY_SHA256}  $tmp/trivy.tar.gz" | sha256sum -c -
tar -xzf "$tmp/trivy.tar.gz" -C "$tmp" trivy
mkdir -p "$dest"
install -m 0755 "$tmp/trivy" "$dest/trivy"

installed="$("$dest/trivy" --version | awk '/^Version:/ {print $2}')"
if [ "$installed" != "$TRIVY_VERSION" ]; then
  echo "install-trivy: expected Trivy $TRIVY_VERSION, got '$installed'" >&2
  exit 1
fi
echo "installed Trivy $installed into $dest"
