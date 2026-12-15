# Shared helpers for TraceGuard scripts (sourced, not executed).
set -euo pipefail
export MSYS_NO_PATHCONV=1          # stop Git Bash on Windows from rewriting /paths
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLUSTER=traceguard
CTX=kind-$CLUSTER
K="kubectl --context $CTX"
if [ -x "$ROOT/.venv/Scripts/python.exe" ]; then PY="$ROOT/.venv/Scripts/python.exe";
elif [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"; else PY=""; fi
log() { echo -e "\033[1;34m[traceguard]\033[0m $*"; }
need() { command -v "$1" >/dev/null 2>&1 || { echo "missing required tool: $1"; exit 1; }; }
