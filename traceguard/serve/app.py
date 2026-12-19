"""FastAPI inference service.

Roles (TG_ROLE, see traceguard/serve/config.py):
  all        (default, local compose) a background thread reads OTLP spans from Kafka, builds
             10 s windows, scores each finished window and publishes it; HTTP serves the result
  predictor  the same background work; one active replica per span partition, others standby
  api        HTTP only: predictions come from the traceguard.risk topic (any number of replicas)

Endpoints (auth per docs: viewer = any signed-in role; TG_AUTH_MODE=none in dev):
  GET  /healthz  liveness (public)
  GET  /readyz   readiness (public): config valid, model usable, Kafka reachable
  GET  /metrics  Prometheus metrics (public on the pod port; not routed by the ingress)
  GET  /health   details for humans (viewer)
  GET  /predict  latest prediction (viewer)
  GET  /history  last N predictions, oldest first (viewer)
  POST /predict  score a caller-supplied [L, N, F] block of raw windows (viewer)
  GET  /me       the authenticated caller (viewer)
  /docs, /redoc, /openapi.json only when TG_DOCS_ENABLED (default on in dev/test only)

Environment: TG_BUNDLE, TG_BUNDLE_MANIFEST, TG_MODEL_REQUIRED, TG_KAFKA_BOOTSTRAP (legacy
TG_KAFKA), TG_CONSUME=0 disables the Kafka thread (tests), TG_PUBLISH=0 disables publishing,
TG_HISTORY_WINDOWS, TG_PIPELINE_STALL_S, TG_MAX_BODY_BYTES, TG_CORS_ORIGINS, TG_AUTH_MODE.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import Annotated

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from traceguard import kafka_io, logjson
from traceguard.auth import ViewerPrincipal, add_me_route, build_cors, install_auth
from traceguard.obs import install_http_observability
from traceguard.serve import config
from traceguard.serve import metrics as M
from traceguard.serve.config import MODEL_EXIT_CODE, ServeConfig
from traceguard.serve.pipeline import (
    RiskReader,
    ServeState,
    SpanPipeline,
    _RateLimitedLog,
    default_consumer_factory,
    default_reader_factory,
)
from traceguard.serve.predictor import Predictor
from traceguard.serve.publish import Publisher
from traceguard.settings import docs_enabled, env_str, validate_or_exit

log = logging.getLogger("traceguard.serve")
SHUTDOWN_JOIN_S = 15.0
FLUSH_TIMEOUT_S = 10.0


def model_exit_code(predictor: Predictor, cfg: ServeConfig) -> int | None:
    """MODEL_EXIT_CODE when the model is required but not usable, else None (keep serving)."""
    if predictor.model is None and cfg.model_required:
        return MODEL_EXIT_CODE
    return None


class Service:
    """Everything one running process owns: predictor, state, Kafka thread, producer."""

    def __init__(self, cfg: ServeConfig):
        self.cfg = cfg
        self.predictor = Predictor(cfg.bundle, cfg.manifest, require_manifest=cfg.model_required)
        self.state = ServeState(cfg, self.predictor)
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.producer = None
        self.publisher: Publisher | None = None

    def check_model(self) -> None:
        p = self.predictor
        if p.model is None:
            M.MODEL_LOAD_FAILURES.inc()
            code = model_exit_code(p, self.cfg)
            if code is not None:
                log.error("model bundle is not usable and TG_MODEL_REQUIRED is true; exiting",
                          extra={"error": p.load_error, "exit_code": code,
                                 "bundle": str(self.cfg.bundle)})
                raise SystemExit(code)
            log.error("model bundle failed to load; serving with the FALLBACK rule "
                      "(allowed because TG_MODEL_REQUIRED is false)",
                      extra={"error": p.load_error, "bundle": str(self.cfg.bundle)})
        elif p.manifest is None:
            log.warning("model bundle loaded without a manifest: its checksum was not verified",
                        extra={"manifest": str(self.cfg.manifest)})

    def start(self) -> None:
        cfg, p = self.cfg, self.predictor
        if cfg.role != "api":  # the scoring roles own the prediction gauges
            M.THRESH.set(p.threshold)
            M.SLO_P99.set(p.slo["p99_ms"])
            M.FALLBACK.set(1.0 if p.mode == "fallback" else 0.0)
            M.MODEL_INFO.labels(name=p.bundle["name"], version=p.version, mode=p.mode).set(1)
        M.PREDICTOR_ACTIVE.set(0.0)
        M.PIPELINE_STALLED.set(0.0)
        rlog = _RateLimitedLog(time.time)
        target = None
        if cfg.consumes_spans:
            from confluent_kafka import Producer

            self.producer = Producer(kafka_io.producer_config(cfg.component))
            if cfg.publish:
                self.publisher = Publisher(producer=self.producer, component=cfg.component)
            dlq = kafka_io.DeadLetter(self.producer, cfg.component)
            pipeline = SpanPipeline(cfg, self.state, self.publisher, dlq,
                                    default_consumer_factory(cfg, self.state, rlog),
                                    default_reader_factory(cfg, self.state, rlog))
            target = pipeline.run
        elif cfg.reads_risk:
            target = RiskReader(cfg, self.state,
                                default_reader_factory(cfg, self.state, rlog)).run
        if target is not None:
            self.thread = threading.Thread(target=target, args=(self.stop,), daemon=True,
                                           name=f"traceguard-{cfg.component}-kafka")
            self.thread.start()
        log.info("inference service started",
                 extra={"role": cfg.role, "mode": p.mode, "model_version": p.version,
                        "consume": cfg.consume, "publish": cfg.publish})

    def shutdown(self) -> None:
        """Stop polling, close the consumer (commits), flush the producer."""
        self.stop.set()
        if self.thread is not None:
            self.thread.join(SHUTDOWN_JOIN_S)
            if self.thread.is_alive():
                log.error("Kafka thread did not stop in time")
        if self.producer is not None:
            left = self.producer.flush(FLUSH_TIMEOUT_S)
            if left:
                log.error("messages still queued at shutdown", extra={"queued": left})
        log.info("inference service stopped")


def _json_logs() -> None:
    logjson.setup(env_str("TG_LOG_LEVEL", "INFO").upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers, lg.propagate = [], True
    # our middleware writes one JSON access line per request; uvicorn's would be a duplicate
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _json_logs()
    service = Service(config.load())
    service.check_model()  # may exit with MODEL_EXIT_CODE
    service.start()
    app.state.service = service
    try:
        yield
    finally:
        service.shutdown()


class BodyLimitMiddleware:
    """413 for request bodies larger than TG_MAX_BODY_BYTES (checked before and while reading)."""

    def __init__(self, app, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        length = dict(scope.get("headers", [])).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > self.max_bytes):
            await JSONResponse({"detail": "request body too large"}, 413)(scope, receive, send)
            return
        seen = 0

        async def limited():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    raise HTTPException(413, "request body too large")
            return message

        await self.app(scope, limited, send)


class PredictRequest(BaseModel):
    windows: list[list[list[float]]]  # [L][N][F] raw window features


def _service(request: Request) -> Service:
    service = getattr(request.app.state, "service", None)
    if service is None:
        raise HTTPException(503, "starting")
    return service


def create_app() -> FastAPI:
    _json_logs()
    holder: dict = {}

    def configure() -> None:
        holder["cfg"] = config.load()

    validate_or_exit(log, configure)  # exits 2 on invalid/insecure configuration
    cfg: ServeConfig = holder["cfg"]
    docs = docs_enabled()
    app = FastAPI(title="TraceGuard", lifespan=lifespan, docs_url="/docs" if docs else None,
                  redoc_url="/redoc" if docs else None,
                  openapi_url="/openapi.json" if docs else None)
    app.add_middleware(BodyLimitMiddleware, max_bytes=cfg.max_body_bytes)
    # Dev default "*" (the dashboard may run anywhere); refused with OIDC or in staging/prod.
    validate_or_exit(log, lambda: build_cors(app, "*"), lambda: install_auth(app), kafka=False)
    install_http_observability(app, "api")

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "alive"}

    @app.get("/readyz")
    def readyz(request: Request, response: Response) -> dict:
        service = getattr(request.app.state, "service", None)
        role = service.cfg.role if service else cfg.role
        checks = {"config": True, "scorer_loaded": service is not None,
                  "model": bool(service) and (service.predictor.model is not None
                                              or not service.cfg.model_required),
                  "kafka_connected": bool(service) and (service.state.kafka_ok
                                                        or not service.cfg.consume)}
        ready = all(checks.values())
        if not ready:
            response.status_code = 503
        return {"ready": ready, "checks": checks, "role": role}

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/health")
    def health(request: Request, _p: ViewerPrincipal) -> dict:
        service = getattr(request.app.state, "service", None)
        if service is None:
            return {"status": "loading", "role": cfg.role}
        p, st = service.predictor, service.state
        return {"status": "ok", "model": p.bundle["name"], "mode": p.mode,
                "model_version": p.version, "model_manifest_version": p.manifest_version,
                "model_error": p.load_error, "kafka_connected": st.kafka_ok,
                "buffered_windows": len(p.buffer), "lookback": p.lookback,
                "seconds_since_last_window": (time.time() - st.last_window_at)
                if st.last_window_at else None,
                "last_error": st.last_error, "role": service.cfg.role, "active": st.active,
                "pipeline_stalled": st.pipeline_stalled,
                "schema_version": kafka_io.SCHEMA_VERSION, "history_size": len(st.history)}

    @app.get("/predict")
    def latest_prediction(request: Request, _p: ViewerPrincipal) -> dict:
        service = _service(request)
        latest = service.state.history.latest()
        if latest is None:
            if service.cfg.role == "api":
                raise HTTPException(503, "warming up: no prediction received yet")
            raise HTTPException(503, f"warming up: {len(service.predictor.buffer)} windows "
                                     "buffered")
        return latest

    @app.get("/history")
    def history(request: Request, _p: ViewerPrincipal,
                limit: Annotated[int | None, Query(ge=1)] = None) -> dict:
        service = _service(request)
        n = min(limit or service.cfg.history_windows, service.cfg.history_windows)
        items = service.state.history.last(n)
        return {"role": service.cfg.role, "count": len(items), "items": items}

    @app.post("/predict")
    def predict(request: Request, req: PredictRequest, _p: ViewerPrincipal) -> dict:
        p = _service(request).predictor
        if p.model is None:
            raise HTTPException(503, "fallback mode: no model loaded, raw scoring is unavailable")
        expected = (p.lookback, len(p.bundle["services"]), len(p.bundle["features"]))
        w = req.windows
        ragged = (len(w) != expected[0] or any(len(t) != expected[1] for t in w)
                  or any(len(row) != expected[2] for t in w for row in t))
        if ragged:
            got = [len(w), len(w[0]) if w else 0, len(w[0][0]) if w and w[0] else 0]
            raise HTTPException(422, f"expected shape {list(expected)} with equal-length rows, "
                                     f"got {got} (first entries)")
        x = np.asarray(w, dtype=np.float32)
        if not np.all(np.isfinite(x)):
            raise HTTPException(422, "windows must contain finite numbers")
        t0 = time.perf_counter()
        prob = p.predict_raw(x)
        return {"failure_probability": prob, "alert": prob >= p.threshold,
                "threshold": p.threshold, "inference_seconds": time.perf_counter() - t0}

    add_me_route(app)
    return app


app = create_app()
