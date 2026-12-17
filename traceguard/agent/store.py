"""SQLite state for the incident agent and its workflows (one file, no server).

Tables
  incidents      one row per incident id (alert, brief, status)
  audit_log      every agent step: prompt, LLM response, tool call, tool result, decision
  approvals      approval-gated actions; idempotency_key is UNIQUE so a repeated request
                 never creates a second action
  tasks          team tasks with owners and due times (workflows)
  notifications  customer / team messages that were sent (workflows)
All writes go through this class so the schema lives in one place.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY, opened_at REAL, closed_at REAL, status TEXT,
  alert TEXT, brief TEXT, planner TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, ts REAL, step INTEGER,
  kind TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, action TEXT, args TEXT,
  reason TEXT, idempotency_key TEXT UNIQUE, status TEXT, requested_at REAL,
  decided_at REAL, decided_by TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, title TEXT, team TEXT,
  owner TEXT, due_at REAL, status TEXT, created_at REAL, reminded_at REAL,
  escalated_at REAL, idempotency_key TEXT UNIQUE, detail TEXT);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, channel TEXT, audience TEXT,
  body TEXT, sent_at REAL, idempotency_key TEXT UNIQUE, meta TEXT);
"""


def _dumps(x) -> str:
    return json.dumps(x, default=str, sort_keys=True)


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ---------- incidents
    def open_incident(self, incident_id: str, alert: dict) -> bool:
        """Insert the incident; False if it already exists (idempotent consumer)."""
        try:
            self._exec("INSERT INTO incidents (id, opened_at, status, alert, updated_at) "
                       "VALUES (?, ?, 'investigating', ?, ?)",
                       (incident_id, time.time(), _dumps(alert), time.time()))
            return True
        except sqlite3.IntegrityError:
            return False

    def set_brief(self, incident_id: str, brief: dict, planner: str) -> None:
        self._exec("UPDATE incidents SET brief=?, planner=?, status='briefed', updated_at=? "
                   "WHERE id=?", (_dumps(brief), planner, time.time(), incident_id))

    def close_incident(self, incident_id: str) -> None:
        self._exec("UPDATE incidents SET status='resolved', closed_at=?, updated_at=? "
                   "WHERE id=? AND closed_at IS NULL", (time.time(), time.time(), incident_id))

    def incident(self, incident_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM incidents WHERE id=?", (incident_id,))
        return _decode(rows[0], ("alert", "brief")) if rows else None

    def incidents(self, limit: int = 50) -> list[dict]:
        return [_decode(r, ("alert", "brief")) for r in
                self._rows("SELECT * FROM incidents ORDER BY opened_at DESC LIMIT ?", (limit,))]

    # ---------- audit log
    def audit(self, incident_id: str, step: int, kind: str, payload) -> None:
        self._exec("INSERT INTO audit_log (incident_id, ts, step, kind, payload) "
                   "VALUES (?, ?, ?, ?, ?)", (incident_id, time.time(), step, kind,
                                              _dumps(payload)))

    def audit_trail(self, incident_id: str) -> list[dict]:
        return [_decode(r, ("payload",)) for r in self._rows(
            "SELECT * FROM audit_log WHERE incident_id=? ORDER BY id", (incident_id,))]

    # ---------- approvals
    def request_approval(self, incident_id: str, action: str, args: dict, reason: str) -> dict:
        key = f"{incident_id}:{action}:{_dumps(args)}"
        try:
            self._exec("INSERT INTO approvals (incident_id, action, args, reason, "
                       "idempotency_key, status, requested_at) VALUES (?,?,?,?,?, 'pending', ?)",
                       (incident_id, action, _dumps(args), reason, key, time.time()))
        except sqlite3.IntegrityError:
            pass  # same request again: return the existing one
        return self.approval_by_key(key)

    def approval_by_key(self, key: str) -> dict:
        return _decode(self._rows("SELECT * FROM approvals WHERE idempotency_key=?",
                                  (key,))[0], ("args", "result"))

    def approval(self, approval_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM approvals WHERE id=?", (approval_id,))
        return _decode(rows[0], ("args", "result")) if rows else None

    def approvals(self, status: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM approvals", ()
        if status:
            sql, args = sql + " WHERE status=?", (status,)
        return [_decode(r, ("args", "result")) for r in self._rows(sql + " ORDER BY id DESC",
                                                                  args)]

    def decide(self, approval_id: int, approve: bool, who: str) -> bool:
        """pending -> approved/rejected. False if it was already decided (idempotent)."""
        cur = self._exec("UPDATE approvals SET status=?, decided_at=?, decided_by=? "
                         "WHERE id=? AND status='pending'",
                         ("approved" if approve else "rejected", time.time(), who, approval_id))
        return cur.rowcount == 1

    def claim_for_execution(self, approval_id: int) -> bool:
        """approved -> executing, exactly once (guards against double execution)."""
        cur = self._exec("UPDATE approvals SET status='executing' WHERE id=? AND "
                         "status='approved'", (approval_id,))
        return cur.rowcount == 1

    def finish_execution(self, approval_id: int, ok: bool, result: dict) -> None:
        self._exec("UPDATE approvals SET status=?, result=? WHERE id=?",
                   ("executed" if ok else "failed", _dumps(result), approval_id))

    # ---------- tasks
    def add_task(self, incident_id: str, title: str, team: str, owner: str, due_at: float,
                 detail: str = "", now: float | None = None) -> dict:
        key = f"{incident_id}:{team}:{title}"
        try:
            self._exec("INSERT INTO tasks (incident_id, title, team, owner, due_at, status, "
                       "created_at, idempotency_key, detail) VALUES (?,?,?,?,?, 'open', ?,?,?)",
                       (incident_id, title, team, owner, due_at, now or time.time(), key,
                        detail))
        except sqlite3.IntegrityError:
            pass
        return self._rows("SELECT * FROM tasks WHERE idempotency_key=?", (key,))[0]

    def tasks(self, incident_id: str | None = None, status: str | None = None) -> list[dict]:
        sql, args, where = "SELECT * FROM tasks", [], []
        if incident_id:
            where.append("incident_id=?")
            args.append(incident_id)
        if status:
            where.append("status=?")
            args.append(status)
        if where:
            sql += " WHERE " + " AND ".join(where)
        return self._rows(sql + " ORDER BY due_at", tuple(args))

    def update_task(self, task_id: int, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))

    # ---------- notifications
    def add_notification(self, incident_id: str, channel: str, audience: str, body: str,
                         meta: dict | None = None, now: float | None = None) -> bool:
        key = f"{incident_id}:{channel}:{audience}"
        try:
            self._exec("INSERT INTO notifications (incident_id, channel, audience, body, "
                       "sent_at, idempotency_key, meta) VALUES (?,?,?,?,?,?,?)",
                       (incident_id, channel, audience, body, now or time.time(), key,
                        _dumps(meta or {})))
            return True
        except sqlite3.IntegrityError:
            return False

    def notifications(self, incident_id: str | None = None) -> list[dict]:
        if incident_id:
            rows = self._rows("SELECT * FROM notifications WHERE incident_id=? ORDER BY id",
                              (incident_id,))
        else:
            rows = self._rows("SELECT * FROM notifications ORDER BY id DESC")
        return [_decode(r, ("meta",)) for r in rows]


def _decode(row: dict, json_cols: tuple[str, ...]) -> dict:
    for c in json_cols:
        if row.get(c):
            row[c] = json.loads(row[c])
    return row
