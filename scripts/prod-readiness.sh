#!/usr/bin/env bash
# Thin wrapper: the READ-ONLY production readiness gate lives in scripts/prod_readiness.py.
#   bash scripts/prod-readiness.sh --context NAME --expect-server URL [--skip-network] ...
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
if [ -x "$root/.venv/Scripts/python.exe" ] || [ -x "$root/.venv/Scripts/python" ]; then
  py="$root/.venv/Scripts/python"
elif [ -x "$root/.venv/bin/python" ]; then
  py="$root/.venv/bin/python"
else
  echo "No project virtualenv in $root/.venv: create it with 'make venv' (uv venv --python 3.12 .venv)." >&2
  exit 2
fi
exec "$py" "$root/scripts/prod_readiness.py" "$@"
