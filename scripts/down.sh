#!/usr/bin/env bash
# Tear everything down (the kind cluster and the compose stack).
source "$(dirname "$0")/common.sh"
cd "$ROOT"
docker compose -f deploy/compose.yaml down -v || true
kind delete cluster --name "$CLUSTER" || true
