# Decisions log

Each entry: date, decision, reason, alternatives considered.

## 2026-12-15 — Brief reconstructed
The brief file `TraceGuard-Prompt.txt` was empty (0 bytes). The owner said to continue, so
docs/BRIEF.md is rebuilt from the kickoff instructions and is clearly marked as rebuilt.

## 2026-12-15 — Tooling without admin rights
The account is not admin and winget is missing. helm 3.16.4 came from get.helm.sh, and GNU
make 4.4.1 came from the MSYS2 package (it runs inside Git Bash). Both are installed in `~/bin`.

## 2026-12-15 — Python 3.12 for the project
The system Python is 3.14. ML wheels (torch, confluent-kafka) are most reliable on 3.12, so the
project venv is built with `uv venv --python 3.12`.

## 2026-12-15 — Split: kind for the app, Docker Compose for the data plane
Online Boutique, the OTel Collector and fault injection run in kind (realistic Kubernetes).
Kafka, Jaeger, Prometheus, Grafana and the inference API run in Docker Compose on the same
Docker network as kind (`kind`). That keeps the cluster small (16 GB Docker limit) and makes the
data plane easy to restart without touching the app.

## 2026-12-15 — CPU-only, small models
There is no NVIDIA GPU (AMD Radeon 780M iGPU), so all training runs on the CPU. The models stay
small (well under 1M parameters) and the dataset uses 10 s windows.
