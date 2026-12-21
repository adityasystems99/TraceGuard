#!/usr/bin/env bash
# Inject a ramping fault and show TraceGuard alerting on Grafana before the SLO breaks.
source "$(dirname "$0")/common.sh"
cd "$ROOT" || exit 1
[ -n "$PY" ] || { echo "no .venv found; run: make venv"; exit 1; }
log "open Grafana now: http://localhost:3000/d/traceguard"
"$PY" -m traceguard.demo "$@"
