# TraceGuard backend image (CPU-only). One image runs four roles, picked by command and env:
#   api / all (default CMD): uvicorn traceguard.serve.app:app        (TG_ROLE=api | all)
#   predictor:               the same command with TG_ROLE=predictor
#   agent:                   python -m traceguard.agent.service       (TG_AGENT_HOST=0.0.0.0)
#   migrate:                 python -m traceguard.agent.migrate
# It runs as uid/gid 10001 and works with a read-only root filesystem plus a writable /tmp.

# Base image pinned by digest (python:3.12-slim-bookworm, multi-arch index).
ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:77ef0923e54ba27cd858ab39addb22d0e6cddb22165b8618429c9065dbf3fe68

# ---------- builder: virtualenv from the hash-pinned runtime lock, app code ----------
FROM ${PYTHON_IMAGE} AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
COPY requirements-runtime.lock /tmp/requirements-runtime.lock
# --require-hashes: every wheel must match the lock; --no-deps: the lock is the full closure.
RUN /opt/venv/bin/pip install --require-hashes --no-deps -r /tmp/requirements-runtime.lock

# kubectl is deliberately NOT installed. The pinned v1.33-1.35 binaries carry unfixed HIGH
# vulnerabilities (Go stdlib, x/net, x/text). The agent's Kubernetes tools (logs, deploys, config
# changes, deployment/pod state) and approved scale/rollback actions therefore report
# "kubectl is not installed in this image" and the agent states that evidence is unavailable.
# Restore it, or replace it with Kubernetes API calls, before enabling those features.

# Application code: only the runtime packages (no research, demo, RefundGuard or MCP code).
COPY traceguard /app/traceguard
RUN set -eu; cd /app/traceguard; \
    rm -rf refundguard faults mcp_server demo.py eval_report.py evaluation.py results.py \
           rootcause_eval.py plotstyle.py models/train.py data/report.py collect/run_collection.py; \
    find /app -name '__pycache__' -prune -exec rm -rf {} +; \
    /opt/venv/bin/python -m compileall -q /app/traceguard

# ---------- runtime ----------
FROM ${PYTHON_IMAGE} AS runtime

ARG VERSION=0.0.0-dev
ARG REVISION=unknown
ARG CREATED=unknown
ARG SOURCE=https://github.com/adityasystems99/TraceGuard
ARG LICENSES=NOASSERTION
LABEL org.opencontainers.image.title="traceguard" \
      org.opencontainers.image.description="TraceGuard inference API, predictor, incident agent and DB migrations" \
      org.opencontainers.image.source="${SOURCE}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.created="${CREATED}" \
      org.opencontainers.image.licenses="${LICENSES}"

RUN groupadd --system --gid 10001 traceguard \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /tmp \
            --shell /usr/sbin/nologin traceguard

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app/traceguard /app/traceguard
# Model bundle and its manifest (bundle.json, when present). The glob needs bundle.pt to exist.
COPY deploy/model/bundle.* /app/deploy/model/
# Files the agent reads relative to the source tree.
COPY deploy/ownership.yaml /app/deploy/ownership.yaml
COPY docs/runbooks /app/docs/runbooks
COPY results/full/rootcause_rules.json /app/results/full/rootcause_rules.json

WORKDIR /app
# HOME and MPLCONFIGDIR point at /tmp, the only writable path (an emptyDir in Kubernetes).
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    MPLCONFIGDIR=/tmp \
    TG_BUNDLE=/app/deploy/model/bundle.pt \
    TG_KAFKA=kafka:9092 \
    TG_POSTMORTEM_DIR=/tmp/postmortems \
    TG_HEALTH_PORT=8000

USER 10001:10001
EXPOSE 8000 8001
# Liveness only (no dependency checks). Kubernetes uses its own probes; set TG_HEALTH_PORT=8001
# when running the agent under plain Docker.
HEALTHCHECK --interval=10s --timeout=5s --retries=6 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('TG_HEALTH_PORT', '8000'), timeout=4)"]
# Default: the API in the local single-process mode. Compose overrides the host for dual-stack.
CMD ["uvicorn", "traceguard.serve.app:app", "--host", "0.0.0.0", "--port", "8000"]
