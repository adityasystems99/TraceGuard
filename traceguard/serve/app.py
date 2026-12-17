"""FastAPI inference service.

A background thread reads OTLP spans from Kafka, builds 10 s windows and scores each finished
window with the model. Endpoints:
  GET  /health   liveness + readiness details (human-readable)
  GET  /healthz  liveness (the process is up)
  GET  /readyz   readiness: 200 only when a scorer is loaded and Kafka is connected
  GET  /predict  latest prediction (failure probability, alert, suggested mitigation)
  POST /predict  score a caller-supplied [L, N, F] block of raw windows (testing/benchmarks)
  GET  /metrics  Prometheus metrics (scraped by Prometheus, shown in Grafana)

Environment: TG_BUNDLE (model bundle path), TG_KAFKA (bootstrap servers),
TG_CONSUME=0 disables the Kafka thread (tests), TG_PUBLISH=0 disables publishing to
traceguard.risk / traceguard.alerts.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel

from traceguard import logjson
from traceguard.collect.otlp import decode_traces
from traceguard.collect.windows import WindowAggregator
from traceguard.serve.predictor import Predictor
from traceguard.serve.publish import Publisher

PROB = Gauge("traceguard_failure_probability", "Predicted probability of an SLO breach soon")
ALERT = Gauge("traceguard_alert", "1 if failure probability >= alert threshold")
THRESH = Gauge("traceguard_alert_threshold", "Alert threshold chosen on validation data")
SLO_BREACH = Gauge("traceguard_slo_breach", "1 if the frontend SLO is breached in this window")
FE_P99 = Gauge("traceguard_frontend_p99_ms", "Frontend p99 latency (ms) in the last window")
FE_ERR = Gauge("traceguard_frontend_error_rate", "Frontend error rate in the last window")
FE_RPS = Gauge("traceguard_frontend_rps", "Frontend requests/second in the last window")
SLO_P99 = Gauge("traceguard_slo_p99_ms", "Frontend p99 latency SLO (ms)")
SVC_P95 = Gauge("traceguard_service_p95_ms", "Per-service p95 latency (ms)", ["service"])
CALLER_P95 = Gauge("traceguard_service_caller_p95_ms",
                   "p95 latency (ms) of calls to the service, as measured by its callers",
                   ["service"])
SUSPECT = Gauge("traceguard_suspect_service", "Service suggested for mitigation (value=1)",
                ["service", "symptom", "suggestion"])
SVC_RISK = Gauge("traceguard_service_risk",
                 "Per-service abnormality (robust z of latency/error vs normal)", ["service"])
TTF = Gauge("traceguard_estimated_seconds_to_failure",
            "Model's time-to-failure estimate while alerting (-1 when not alerting)")
WINDOWS = Counter("traceguard_windows_total", "Windows processed")
SPANS = Counter("traceguard_spans_total", "Spans consumed from Kafka")
RISK_RATIO = Gauge("traceguard_risk_ratio", "Risk score / alert threshold (>= 1 means alerting)")
INCIDENT_OPEN = Gauge("traceguard_incident_open", "1 while the alert policy has an open incident")
MODEL_INFO = Gauge("traceguard_model_info", "Scorer in use (value=1)", ["name", "version", "mode"])
FALLBACK = Gauge("traceguard_fallback_mode", "1 when the fallback rule scores instead of the model")
PUBLISHED = Gauge("traceguard_published_messages", "Messages published to Kafka", ["outcome"])
INFER = Histogram("traceguard_inference_seconds", "Model inference time per window",
                  buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0))


class State:
    predictor: Predictor | None = None
    kafka_ok: bool = False
    publisher: Publisher | None = None
    last_window_at: float = 0.0
    stop = threading.Event()
    error: str | None = None


state = State()


log = logging.getLogger("traceguard.serve")


def record(pred: dict) -> None:
    if pred["failure_probability"] is not None:
        PROB.set(pred["failure_probability"])
    RISK_RATIO.set(pred["risk_ratio"])
    INCIDENT_OPEN.set(1.0 if pred["incident_id"] else 0.0)
    FALLBACK.set(1.0 if pred["mode"] == "fallback" else 0.0)
    MODEL_INFO.clear()
    MODEL_INFO.labels(name=state.predictor.bundle["name"], version=pred["model_version"],
                      mode=pred["mode"]).set(1)
    ALERT.set(1.0 if pred["alert"] else 0.0)
    SLO_BREACH.set(1.0 if pred["slo_breach_now"] else 0.0)
    FE_P99.set(pred["frontend_p99_ms"])
    FE_ERR.set(pred["frontend_error_rate"])
    FE_RPS.set(pred["frontend_rps"])
    for s, v in pred["service_p95_ms"].items():
        SVC_P95.labels(service=s).set(v)
    for s, v in pred.get("service_caller_p95_ms", {}).items():
        CALLER_P95.labels(service=s).set(v)
    for s, v in pred["service_risk"].items():
        SVC_RISK.labels(service=s).set(v)
    ttf = pred.get("estimated_seconds_to_failure")
    TTF.set(ttf if ttf is not None else -1)
    SUSPECT.clear()
    m = pred["mitigation"]
    if pred["alert"]:
        SUSPECT.labels(service=m["service"], symptom=m["symptom"],
                       suggestion=m["suggestion"]).set(1)
    INFER.observe(pred["inference_seconds"])
    events, state.predictor.events = state.predictor.events, []
    for ev in events:
        log.info("alert event", extra={"event": ev["type"], "incident_id": ev["incident_id"],
                                       "mode": ev["mode"]})
    if state.publisher is not None:
        state.publisher.publish(pred, events)
        PUBLISHED.labels(outcome="sent").set(state.publisher.sent)
        PUBLISHED.labels(outcome="dropped").set(state.publisher.dropped)


def consume_loop(bootstrap: str) -> None:
    from confluent_kafka import Consumer

    agg = WindowAggregator(window_s=state.predictor.bundle["window_s"])
    while not state.stop.is_set():
        try:
            group = f"traceguard-serve-{int(time.time())}"  # fresh group: start at live end
            c = Consumer({"bootstrap.servers": bootstrap, "group.id": group,
                          "auto.offset.reset": "latest", "enable.auto.commit": True})
            c.subscribe(["otlp_spans"])
            state.kafka_ok = True
            last_pop = 0.0
            while not state.stop.is_set():
                msg = c.poll(0.5)
                caught_up = msg is None
                if msg is not None and not msg.error():
                    spans = decode_traces(msg.value())
                    SPANS.inc(len(spans))
                    agg.add(spans)
                now = time.time()
                if now - last_pop >= 1.0:
                    last_pop = now
                    for w in agg.pop_ready(agg.clock(int(now * 1e9), caught_up)):
                        WINDOWS.inc()
                        state.last_window_at = now
                        pred = state.predictor.push(w)
                        if pred:
                            record(pred)
            c.close()
        except Exception as e:  # keep serving; retry the connection
            state.kafka_ok = False
            state.error = repr(e)
            time.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logjson.setup()
    bundle = Path(os.environ.get("TG_BUNDLE", "models/serve/bundle.pt"))
    state.predictor = Predictor(bundle)
    if state.predictor.mode == "fallback":
        log.error("model bundle failed to load; serving with the fallback rule",
                  extra={"error": state.predictor.load_error})
    THRESH.set(state.predictor.threshold)
    SLO_P99.set(state.predictor.slo["p99_ms"])
    FALLBACK.set(1.0 if state.predictor.mode == "fallback" else 0.0)
    MODEL_INFO.labels(name=state.predictor.bundle["name"], version=state.predictor.version,
                      mode=state.predictor.mode).set(1)
    kafka = os.environ.get("TG_KAFKA", "kafka:9092")
    if os.environ.get("TG_PUBLISH", "1") == "1" and os.environ.get("TG_CONSUME", "1") == "1":
        state.publisher = Publisher(kafka)
    if os.environ.get("TG_CONSUME", "1") == "1":
        t = threading.Thread(target=consume_loop,
                             args=(kafka,), daemon=True)
        t.start()
    yield
    state.stop.set()
    if state.publisher is not None:
        state.publisher.flush()


app = FastAPI(title="TraceGuard", lifespan=lifespan)
# The web dashboard (e.g. on Vercel, or localhost:5173) calls this API from the browser.
# The API is read-only, so any origin is allowed by default; restrict it with TG_CORS_ORIGINS.
app.add_middleware(CORSMiddleware,
                   allow_origins=os.environ.get("TG_CORS_ORIGINS", "*").split(","),
                   allow_methods=["GET", "POST"], allow_headers=["*"])


class PredictRequest(BaseModel):
    windows: list[list[list[float]]]  # [L][N][F] raw window features


@app.get("/health")
def health() -> dict:
    p = state.predictor
    return {"status": "ok" if p else "loading", "model": p.bundle["name"] if p else None,
            "mode": p.mode if p else None, "model_version": p.version if p else None,
            "kafka_connected": state.kafka_ok, "buffered_windows": len(p.buffer) if p else 0,
            "lookback": p.lookback if p else None,
            "seconds_since_last_window": (time.time() - state.last_window_at)
            if state.last_window_at else None, "last_error": state.error}


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "alive"}


@app.get("/readyz")
def readyz(response: Response) -> dict:
    p = state.predictor
    consuming = os.environ.get("TG_CONSUME", "1") == "1"
    checks = {"scorer_loaded": p is not None,
              "kafka_connected": state.kafka_ok or not consuming}
    ready = all(checks.values())
    if not ready:
        response.status_code = 503
    return {"ready": ready, "checks": checks, "mode": p.mode if p else None}


@app.get("/predict")
def latest_prediction() -> dict:
    p = state.predictor
    if p is None or p.latest is None:
        raise HTTPException(503, f"warming up: {len(p.buffer) if p else 0} windows buffered")
    return p.latest


@app.post("/predict")
def predict(req: PredictRequest) -> dict:
    p = state.predictor
    if p.model is None:
        raise HTTPException(503, "fallback mode: no model loaded, raw scoring is unavailable")
    x = np.asarray(req.windows, dtype=np.float32)
    expected = (p.lookback, len(p.bundle["services"]), len(p.bundle["features"]))
    if x.shape != expected:
        raise HTTPException(422, f"expected shape {list(expected)}, got {list(x.shape)}")
    t0 = time.perf_counter()
    prob = p.predict_raw(x)
    return {"failure_probability": prob, "alert": prob >= p.threshold,
            "threshold": p.threshold, "inference_seconds": time.perf_counter() - t0}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
