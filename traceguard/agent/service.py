"""Incident agent service (FastAPI, port 8001).

A background thread consumes `traceguard.alerts`:
  incident_opened -> investigate (one worker thread, so investigations never overlap)
  incident_closed -> mark resolved
After each event the workflows run (notices, tasks, support draft; postmortem on close), and a
ticker checks tasks for reminders and escalations every TG_TASK_CHECK_S seconds.
Alerts older than TG_AGENT_MAX_ALERT_AGE_S (default 300 s) are ignored: after a laptop suspend
the predictor replays its backlog, and investigating a stale alert would describe the present
as if it were the past.

Endpoints (used by the web UI):
  GET  /healthz /readyz
  GET  /incidents, /incidents/{id}       brief, audit trail, approvals, tasks, notifications
  GET  /approvals?status=pending
  POST /approvals/{id}/approve|reject    {"by": "<name>"}; approving runs the action once
  GET  /notifications, /tasks; POST /tasks/{id}/done; GET /incidents/{id}/postmortem

Approving runs kubectl, so the service binds to 127.0.0.1 and only allows the local UI's origin
by default (TG_AGENT_HOST, TG_CORS_ORIGINS); decisions must be JSON, so a plain HTML form on
another site cannot trigger one. TG_AGENT_RECORD_DIR=<dir> saves every backend response of each
investigation (replay fixtures for tests).

Run: python -m traceguard.agent.service   (env: TG_DB, TG_KAFKA_HOST, TG_API_URL, ...)
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from traceguard import logjson
from traceguard.agent import approvals, workflows
from traceguard.agent.loop import run_incident
from traceguard.agent.planners import make_planner
from traceguard.agent.replay import RecordingBackend
from traceguard.agent.store import Store
from traceguard.agent.tools import LiveBackend

log = logging.getLogger("traceguard.agent.service")


class State:
    store: Store | None = None
    backend = None
    kafka_ok = False
    stop = threading.Event()
    work: queue.Queue = queue.Queue()
    hooks: list = []  # callables(event, store, backend) run after each alert event


state = State()


def handle_event(ev: dict, store: Store, backend, now: float | None = None) -> str:
    """Process one alert event. Returns what happened (for logs and tests)."""
    now = now or time.time()
    max_age = float(os.environ.get("TG_AGENT_MAX_ALERT_AGE_S", "300"))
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
        store.close_incident(ev["incident_id"])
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


def worker() -> None:
    while not state.stop.is_set():
        try:
            ev = state.work.get(timeout=0.5)
        except queue.Empty:
            continue
        try:
            out = handle_event(ev, state.store, state.backend)
            log.info("alert event handled", extra={"incident_id": ev.get("incident_id"),
                                                   "event": ev.get("type"), "result": out})
        except Exception:
            log.exception("investigation failed", extra={"incident_id": ev.get("incident_id")})


def ticker() -> None:
    period = float(os.environ.get("TG_TASK_CHECK_S", "30"))
    while not state.stop.wait(period):
        try:
            for e in workflows.check_tasks(state.store):
                log.info("task event", extra=e)
        except Exception:
            log.exception("task check failed")


def consume(bootstrap: str) -> None:
    from confluent_kafka import Consumer

    while not state.stop.is_set():
        try:
            c = Consumer({"bootstrap.servers": bootstrap,
                          "group.id": os.environ.get("TG_AGENT_GROUP", "traceguard-agent"),
                          "auto.offset.reset": "latest", "enable.auto.commit": True})
            c.subscribe(["traceguard.alerts"])
            state.kafka_ok = True
            while not state.stop.is_set():
                msg = c.poll(0.5)
                if msg is None or msg.error():
                    continue
                try:
                    state.work.put(json.loads(msg.value()))
                except ValueError:
                    log.warning("bad alert message skipped")
            c.close()
        except Exception as e:
            state.kafka_ok = False
            log.warning("kafka consumer error, retrying", extra={"error": repr(e)})
            time.sleep(5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logjson.setup()
    state.store = Store(os.environ.get("TG_DB", "data/traceguard.db"))
    state.backend = LiveBackend()
    state.stop.clear()
    state.hooks = [workflows.on_event] if os.environ.get("TG_WORKFLOWS", "1") == "1" else []
    threads = [threading.Thread(target=worker, daemon=True),
               threading.Thread(target=ticker, daemon=True)]
    if os.environ.get("TG_AGENT_CONSUME", "1") == "1":
        threads.append(threading.Thread(
            target=consume, args=(os.environ.get("TG_KAFKA_HOST", "localhost:29092"),),
            daemon=True))
    for t in threads:
        t.start()
    yield
    state.stop.set()


app = FastAPI(title="TraceGuard incident agent", lifespan=lifespan)
app.add_middleware(CORSMiddleware,
                   allow_origins=os.environ.get(
                       "TG_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(","),
                   allow_methods=["GET", "POST"], allow_headers=["*"])


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "alive"}


@app.get("/readyz")
def readyz(response: Response) -> dict:
    checks = {"db": state.store is not None,
              "kafka_connected": state.kafka_ok or os.environ.get("TG_AGENT_CONSUME", "1") != "1"}
    if not all(checks.values()):
        response.status_code = 503
    return {"ready": all(checks.values()), "checks": checks}


@app.get("/incidents")
def incidents(limit: int = 50) -> list[dict]:
    return state.store.incidents(limit)


@app.get("/incidents/{incident_id}")
def incident(incident_id: str) -> dict:
    inc = state.store.incident(incident_id)
    if inc is None:
        raise HTTPException(404, "unknown incident")
    return {**inc, "audit": state.store.audit_trail(incident_id),
            "approvals": [a for a in state.store.approvals() if a["incident_id"] == incident_id],
            "tasks": state.store.tasks(incident_id),
            "notifications": state.store.notifications(incident_id)}


@app.get("/approvals")
def list_approvals(status: str | None = None) -> list[dict]:
    return state.store.approvals(status)


class Decision(BaseModel):
    by: str = "ui"


@app.post("/approvals/{approval_id}/{verdict}")
def decide(approval_id: int, verdict: str, body: Decision) -> dict:
    if verdict not in ("approve", "reject"):
        raise HTTPException(404, "use approve or reject")
    a = state.store.approval(approval_id)
    if a is None:
        raise HTTPException(404, "unknown approval")
    changed = state.store.decide(approval_id, verdict == "approve", body.by)
    state.store.audit(a["incident_id"], 0, "approval_decision",
                      {"approval_id": approval_id, "verdict": verdict, "by": body.by,
                       "changed": changed})
    if verdict == "approve":
        return approvals.execute(state.store, approval_id, state.backend)
    return state.store.approval(approval_id)


@app.get("/incidents/{incident_id}/postmortem")
def get_postmortem(incident_id: str) -> Response:
    try:
        text = workflows.postmortem(state.store, incident_id)
    except KeyError:
        raise HTTPException(404, "unknown incident") from None
    return Response(text, media_type="text/markdown")


@app.get("/notifications")
def notifications(incident_id: str | None = None) -> list[dict]:
    return state.store.notifications(incident_id)


@app.get("/tasks")
def tasks(incident_id: str | None = None, status: str | None = None) -> list[dict]:
    return state.store.tasks(incident_id, status)


@app.post("/tasks/{task_id}/done")
def task_done(task_id: int, body: Decision) -> dict:
    if not any(t["id"] == task_id for t in state.store.tasks()):
        raise HTTPException(404, "unknown task")
    workflows.complete_task(state.store, task_id, body.by)
    return [t for t in state.store.tasks() if t["id"] == task_id][0]


def main() -> None:
    import argparse

    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument("--once", action="store_true",
                    help="investigate the current live state once (synthetic alert) and exit")
    ap.add_argument("--record", default=None, help="with --once: save backend responses here")
    a = ap.parse_args()
    if a.once:
        logjson.setup()
        store = Store(os.environ.get("TG_DB", "data/traceguard.db"))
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
        return
    uvicorn.run(app, host=os.environ.get("TG_AGENT_HOST", "127.0.0.1"), port=a.port)


if __name__ == "__main__":
    main()
