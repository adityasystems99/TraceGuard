"""Incident agent service (FastAPI, port 8001).

Background threads (traceguard.agent.worker):
  consumer  reads TG_TOPIC_ALERTS (shared group TG_KAFKA_GROUP_AGENT) into the alert_events
            table, committing each offset only after the DB write (at-least-once; malformed
            messages go to the dead-letter topic)
  worker    takes events from the DB with a lease:
              incident_opened -> investigate      incident_closed -> mark resolved
            then runs the workflows (notices, tasks, support draft; postmortem on close)
  ticker    approval expiry, stuck-execution recovery, task reminders/escalations every
            TG_TASK_CHECK_S seconds, on one replica only (PostgreSQL advisory lock)
Alerts older than TG_AGENT_MAX_ALERT_AGE_S (default 300 s) are recorded as skipped: after a
laptop suspend the predictor replays its backlog, and investigating a stale alert would
describe the present as if it were the past.

Endpoints (roles: viewer < operator < admin; TG_AUTH_MODE=none in dev gives everyone admin)
  GET  /healthz /readyz /metrics                 public (probes and Prometheus)
  GET  /me                                       viewer
  GET  /incidents, /incidents/{id}, /incidents/{id}/postmortem, /approvals, /notifications,
       /tasks                                    viewer
  POST /approvals/{id}/approve|reject            operator; approving runs the action once
  POST /tasks/{id}/done                          operator
Decisions need a JSON body (`{}` or `{"note": "..."}`); identity always comes from the
authenticated principal, a `by` field is ignored. TG_AGENT_RECORD_DIR=<dir> saves every
backend response of each investigation (replay fixtures for tests).

Run: python -m traceguard.agent.service   (env: TG_DATABASE_URL, TG_KAFKA_BOOTSTRAP, ...)
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field

from traceguard import logjson
from traceguard.agent import approvals, workflows
from traceguard.agent import worker as background
from traceguard.agent.db import LeaderLock, check_database_config
from traceguard.agent.loop import run_incident
from traceguard.agent.planners import make_planner
from traceguard.agent.replay import RecordingBackend
from traceguard.agent.store import APPROVAL_STATES, Store
from traceguard.agent.tools import LiveBackend
from traceguard.auth import (
    OperatorPrincipal,
    ViewerPrincipal,
    add_me_route,
    build_cors,
    install_auth,
)
from traceguard.obs import install_http_observability
from traceguard.settings import docs_enabled, env_bool, env_float, env_int, validate_or_exit

log = logging.getLogger("traceguard.agent.service")
DEV_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173"


class State:
    store: Store | None = None
    backend = None
    kafka_ok = False
    stop = threading.Event()
    wake = threading.Event()
    hooks: list = []  # callables(event, store, backend) run after each alert event
    threads: list = []
    inflight: dict = {}
    leader: LeaderLock | None = None


state = State()


def consume_enabled() -> bool:
    return env_bool("TG_AGENT_CONSUME", True)


def handle_event(ev: dict, store: Store, backend, now: float | None = None) -> str:
    """Process one alert event. Returns what happened (for logs and tests)."""
    now = now or time.time()
    max_age = env_float("TG_AGENT_MAX_ALERT_AGE_S", 300.0)
    if ev.get("type") == "incident_opened":
        if now - float(ev.get("window_start", now)) > max_age:
            return "ignored_stale"
        rec_dir = os.environ.get("TG_AGENT_RECORD_DIR")
        rec = RecordingBackend(backend) if rec_dir else backend
        brief = run_incident(ev, store, rec, planner=make_planner())
        if rec_dir and brief:
            out = Path(rec_dir) / f"{ev['incident_id']}.json"
            rec.save(out)
            out.with_suffix(".alert.json").write_text(json.dumps(ev, indent=1), encoding="utf-8")
        result = "investigated" if brief else "duplicate"
    elif ev.get("type") == "incident_closed":
        if store.incident(ev["incident_id"]) is None:
            return "ignored_unknown_incident"  # e.g. its opening alert was stale
        changed = store.close_incident(ev["incident_id"])
        if not changed:
            return "duplicate"
        store.audit(ev["incident_id"], 0, "decision", {
            "event": "incident_closed", "peak_risk_ratio": ev.get("peak_risk_ratio")})
        result = "closed"
    else:
        return "ignored_unknown"
    for hook in state.hooks:
        try:
            hook(ev, store, backend)
        except Exception:
            log.exception("hook failed", extra={"incident_id": ev.get("incident_id")})
    return result


def _handle_queued(ev: dict) -> str:
    return handle_event(ev, state.store, state.backend)


def _start_background(owner: str) -> None:
    store = state.store
    state.leader = LeaderLock(store.db, "traceguard-agent-ticker")
    threads = [
        threading.Thread(target=background.run_worker, name="agent-worker", daemon=True,
                         args=(store, _handle_queued, owner, state.stop, state.wake,
                               state.inflight)),
        threading.Thread(target=background.run_ticker, name="agent-ticker", daemon=True,
                         args=(store, state.leader, state.stop)),
    ]
    if consume_enabled():
        threads.append(threading.Thread(target=background.run_consumer, name="agent-consumer",
                                        daemon=True,
                                        args=(store, state, state.stop, state.wake)))
    state.threads = threads
    for t in threads:
        t.start()


def _stop_background(owner: str) -> None:
    """Graceful shutdown: stop consuming, let the in-flight investigation finish within the
    grace period, otherwise give its lease back so another replica picks it up."""
    state.stop.set()
    state.wake.set()
    grace = env_float("TG_AGENT_SHUTDOWN_GRACE_S", 15.0)
    deadline = time.monotonic() + grace
    for t in state.threads:
        t.join(timeout=max(0.1, deadline - time.monotonic()))
    event_id = state.inflight.get("event_id")
    if event_id is not None and state.store is not None:
        released = state.store.release_event(event_id, owner)
        log.warning("shutdown before the investigation finished; lease released",
                    extra={"event_id": event_id, "released": released})
    if state.leader is not None:
        state.leader.release()
    state.threads = []


def create_app() -> FastAPI:
    docs = docs_enabled()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logjson.setup()
        validate_or_exit(log, check_database_config, kafka=consume_enabled())
        install_auth(app)
        owner = approvals.INSTANCE
        state.store = Store.from_env()
        state.backend = LiveBackend()
        state.stop.clear()
        state.wake.clear()
        state.inflight.clear()
        state.kafka_ok = False
        state.hooks = [workflows.on_event] if env_bool("TG_WORKFLOWS", True) else []
        _start_background(owner)
        try:
            pending = state.store.pending_migrations()
        except Exception as e:  # DB unreachable: /readyz reports it
            pending = None
            log.error("database unreachable at startup", extra={"error": type(e).__name__})
        if pending:
            log.error("database migrations are pending; run python -m traceguard.agent.migrate",
                      extra={"pending": pending})
        try:
            yield
        finally:
            _stop_background(owner)
            state.store.close()

    app = FastAPI(title="TraceGuard incident agent", lifespan=lifespan,
                  docs_url="/docs" if docs else None, redoc_url="/redoc" if docs else None,
                  openapi_url="/openapi.json" if docs else None)
    build_cors(app, DEV_ORIGINS)
    install_http_observability(app, "agent")
    add_me_route(app)
    _routes(app)
    return app


class Decision(BaseModel):
    """Body of a decision. Identity comes from the token: `by` is accepted and ignored."""
    model_config = ConfigDict(extra="ignore")
    by: str | None = Field(None, max_length=200)
    note: str | None = Field(None, max_length=500)


def _routes(app: FastAPI) -> None:
    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "alive"}

    @app.get("/readyz")
    def readyz(response: Response) -> dict:
        store = state.store
        db_ok = store is not None and store.ping()
        try:
            migrations_ok = db_ok and not store.pending_migrations()
        except Exception:
            migrations_ok = False
        checks = {"db": db_ok, "migrations": migrations_ok,
                  "kafka_connected": state.kafka_ok or not consume_enabled()}
        ready = all(checks.values())
        if not ready:
            response.status_code = 503
        return {"ready": ready, "checks": checks}

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/incidents")
    def incidents(_: ViewerPrincipal, limit: int = Query(50, ge=1, le=500)) -> list[dict]:
        return state.store.incidents(limit)

    @app.get("/incidents/{incident_id}")
    def incident(incident_id: str, _: ViewerPrincipal) -> dict:
        inc = state.store.incident(incident_id)
        if inc is None:
            raise HTTPException(404, "unknown incident")
        return {**inc, "audit": state.store.audit_trail(incident_id),
                "approvals": state.store.approvals_for(incident_id),
                "tasks": state.store.tasks(incident_id),
                "notifications": state.store.notifications(incident_id)}

    @app.get("/approvals")
    def list_approvals(_: ViewerPrincipal, status: str | None = None,
                       limit: int = Query(500, ge=1, le=500)) -> list[dict]:
        if status is not None and status not in APPROVAL_STATES:
            raise HTTPException(422, f"status must be one of {', '.join(APPROVAL_STATES)}")
        return state.store.approvals(status, limit)

    @app.post("/approvals/{approval_id}/{verdict}")
    def decide(approval_id: int, verdict: str, body: Decision,
               principal: OperatorPrincipal) -> dict:
        if verdict not in ("approve", "reject"):
            raise HTTPException(404, "use approve or reject")
        try:
            row, outcome = approvals.decide(state.store, approval_id, verdict, principal,
                                            state.backend, note=body.note)
        except KeyError:
            raise HTTPException(404, "unknown approval") from None
        if outcome == "conflict":
            raise HTTPException(409, f"approval is {row['status']}; cannot {verdict} it")
        return row

    @app.get("/incidents/{incident_id}/postmortem")
    def get_postmortem(incident_id: str, _: ViewerPrincipal) -> Response:
        try:
            text = workflows.postmortem(state.store, incident_id)
        except KeyError:
            raise HTTPException(404, "unknown incident") from None
        return Response(text, media_type="text/markdown")

    @app.get("/notifications")
    def notifications(_: ViewerPrincipal, incident_id: str | None = None,
                      limit: int = Query(500, ge=1, le=500)) -> list[dict]:
        return state.store.notifications(incident_id, limit)

    @app.get("/tasks")
    def tasks(_: ViewerPrincipal, incident_id: str | None = None, status: str | None = None,
              limit: int = Query(500, ge=1, le=500)) -> list[dict]:
        return state.store.tasks(incident_id, status, limit)

    @app.post("/tasks/{task_id}/done")
    def task_done(task_id: int, body: Decision, principal: OperatorPrincipal) -> dict:
        row = workflows.complete_task(state.store, task_id, principal)
        if row is None:
            raise HTTPException(404, "unknown task")
        return row


app = create_app()


def main() -> None:
    import argparse

    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=None, help="default: TG_AGENT_PORT or 8001")
    ap.add_argument("--once", action="store_true",
                    help="investigate the current live state once (synthetic alert) and exit")
    ap.add_argument("--record", default=None, help="with --once: save backend responses here")
    a = ap.parse_args()
    if a.once:
        logjson.setup()
        store = Store.from_env()
        backend = LiveBackend()
        rec = RecordingBackend(backend) if a.record else backend
        p = backend.get_json("api", "/predict")
        alert = {"type": "incident_opened", "incident_id": f"manual-{uuid.uuid4().hex[:6]}",
                 "window_start": p["window_start"], "risk_ratio": p["risk_ratio"],
                 "mode": p["mode"], "suspects": p["suspects"], "top_signals": p["top_signals"],
                 "ranking_rule": p.get("ranking_rule", "z-score"),
                 "model_version": p["model_version"]}
        brief = run_incident(alert, store, rec, planner=make_planner())
        if a.record:
            rec.save(Path(a.record))
            Path(a.record).with_suffix(".alert.json").write_text(json.dumps(alert, indent=1),
                                                                 encoding="utf-8")
        print(json.dumps(brief.model_dump(), indent=1, default=str))
        store.close()
        return
    logjson.setup()
    validate_or_exit(log, check_database_config, kafka=consume_enabled())  # exit 2 if invalid
    port = a.port or env_int("TG_AGENT_PORT", 8001)
    # SIGTERM: uvicorn drains HTTP for up to 8 s, then the lifespan shutdown gives the worker
    # TG_AGENT_SHUTDOWN_GRACE_S (15 s); together they fit in a 30 s termination grace period.
    uvicorn.run(app, host=os.environ.get("TG_AGENT_HOST", "127.0.0.1"), port=port,
                timeout_graceful_shutdown=8, log_config=None)


if __name__ == "__main__":
    main()
