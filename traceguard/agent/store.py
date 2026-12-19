"""State for the incident agent and its workflows (SQLite locally, PostgreSQL in production).

Tables (schema: traceguard/agent/migrations)
  incidents      one row per incident id (alert, brief, status)
  audit_log      every agent step: prompt, LLM response, tool call, tool result, decision, with
                 the authenticated actor (subject + name) and request id for human decisions
  approvals      approval-gated actions and their state machine (see approvals.py)
  tasks          team tasks with owners and due times (workflows)
  notifications  customer / team messages that were recorded (workflows)
  alert_events   the durable work queue fed by the Kafka consumer (leases, attempts)
All SQL lives in this class, written once with `?` placeholders (traceguard.agent.db).

Idempotency: every insert that may be repeated uses a unique key with ON CONFLICT DO NOTHING
(no "insert, catch the error" pattern, which would abort a PostgreSQL transaction), and every
state change is a conditional UPDATE (`WHERE id=? AND status=?`), so two replicas racing on the
same row get exactly one winner.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from traceguard.agent import migrate as migrations
from traceguard.agent.db import Database, connect, database_url
from traceguard.logjson import REQUEST_ID

log = logging.getLogger("traceguard.agent.store")

# approvals: states that block proposing the same action again for the same incident
BLOCKING_APPROVAL_STATES = ("pending", "approved", "executing", "succeeded", "rejected")
APPROVAL_STATES = (*BLOCKING_APPROVAL_STATES, "failed", "unknown", "expired")
MAX_LIST = 500
TASK_TIME_COLUMNS = ("reminded_at", "escalated_at")


def _dumps(x) -> str:
    return json.dumps(x, default=str, sort_keys=True)


def _clamp(limit: int | None, default: int = 50) -> int:
    try:
        return max(1, min(int(limit if limit is not None else default), MAX_LIST))
    except (TypeError, ValueError):
        return default


def _actor(actor) -> tuple[str | None, str | None]:
    """(subject, name) from a Principal-like object or a plain string (legacy callers)."""
    if actor is None:
        return None, None
    if isinstance(actor, str):
        return actor, actor
    return getattr(actor, "subject", None), getattr(actor, "name", None)


class Store:
    def __init__(self, path: str | Path = ":memory:", migrate: bool | None = None):
        """`path`: ":memory:", a SQLite file path, or a sqlite:/// / postgresql:// URL.

        migrate=None applies pending migrations when TG_DB_AUTO_MIGRATE allows it (default:
        SQLite outside staging/prod; always for an in-memory database)."""
        target = str(path)
        self.db: Database = connect(target if "://" in target else f"sqlite:///{target}")
        if migrate is None:
            migrate = target == ":memory:" or migrations.auto_migrate_enabled(self.db.dialect)
        if migrate:
            migrations.migrate(self.db)

    @classmethod
    def from_env(cls, migrate: bool | None = None) -> Store:
        return cls(database_url(), migrate=migrate)

    def close(self) -> None:
        self.db.close()

    # ---------- health
    def ping(self) -> bool:
        return self.db.ping()

    def pending_migrations(self) -> list[int]:
        return [m.version for m in migrations.pending(self.db)]

    # ---------- incidents
    def open_incident(self, incident_id: str, alert: dict) -> bool:
        """Insert the incident; False if it already exists (idempotent consumer)."""
        now = time.time()
        r = self.db.execute(
            "INSERT INTO incidents (id, opened_at, status, alert, updated_at) "
            "VALUES (?, ?, 'investigating', ?, ?) ON CONFLICT (id) DO NOTHING",
            (incident_id, now, _dumps(alert), now))
        return r.rowcount == 1

    def needs_investigation(self, incident_id: str) -> bool:
        """True for an incident that was opened but never got a brief (crashed or failed
        investigation), so a retried alert event may investigate it again."""
        row = self.db.one("SELECT status, brief FROM incidents WHERE id=?", (incident_id,))
        return bool(row) and row["status"] == "investigating" and not row["brief"]

    def set_brief(self, incident_id: str, brief: dict, planner: str) -> None:
        # never move a resolved incident back to "briefed"
        self.db.execute(
            "UPDATE incidents SET brief=?, planner=?, updated_at=?, "
            "status=CASE WHEN status='resolved' THEN status ELSE 'briefed' END WHERE id=?",
            (_dumps(brief), planner, time.time(), incident_id))

    def close_incident(self, incident_id: str) -> bool:
        now = time.time()
        r = self.db.execute("UPDATE incidents SET status='resolved', closed_at=?, updated_at=? "
                            "WHERE id=? AND closed_at IS NULL", (now, now, incident_id))
        return r.rowcount == 1

    def incident(self, incident_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM incidents WHERE id=?", (incident_id,))
        return _decode(row, ("alert", "brief")) if row else None

    def incidents(self, limit: int = 50) -> list[dict]:
        return [_decode(r, ("alert", "brief")) for r in self.db.query(
            "SELECT * FROM incidents ORDER BY opened_at DESC LIMIT ?", (_clamp(limit),))]

    # ---------- audit log
    def audit(self, incident_id: str, step: int, kind: str, payload, actor=None) -> None:
        """One audit row. `actor` (a Principal, or a string) is the human behind a decision;
        None means the agent itself. The current HTTP request id is recorded when there is one."""
        subject, name = _actor(actor)
        self.db.execute(
            "INSERT INTO audit_log (incident_id, ts, step, kind, payload, actor_subject, "
            "actor_name, request_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (incident_id, time.time(), step, kind, _dumps(payload), subject, name,
             REQUEST_ID.get()))

    def audit_trail(self, incident_id: str) -> list[dict]:
        return [_decode(r, ("payload",)) for r in self.db.query(
            "SELECT * FROM audit_log WHERE incident_id=? ORDER BY id", (incident_id,))]

    # ---------- approvals
    def request_approval(self, incident_id: str, action: str, args: dict, reason: str,
                         namespace: str | None = None) -> dict:
        """Create a pending approval, or return the existing one for the same action.

        The same action (incident + action + args) is not proposed twice while a row for it is
        pending/approved/executing/succeeded/rejected. After failed, unknown or expired a new
        attempt (attempt + 1, its own idempotency key) is created."""
        action_key = f"{incident_id}:{action}:{_dumps(args)}"
        with self.db.transaction() as tx:
            last = tx.one("SELECT * FROM approvals WHERE action_key=? "
                          "ORDER BY attempt DESC LIMIT 1", (action_key,))
            if last and last["status"] in BLOCKING_APPROVAL_STATES:
                return _decode(last, ("args", "result"))
            attempt = (last["attempt"] + 1) if last else 1
            key = action_key if attempt == 1 else f"{action_key}#{attempt}"
            now = time.time()
            tx.execute("INSERT INTO approvals (incident_id, action, args, reason, "
                       "idempotency_key, status, requested_at, action_key, attempt, namespace, "
                       "updated_at) VALUES (?,?,?,?,?, 'pending', ?,?,?,?,?) "
                       "ON CONFLICT (idempotency_key) DO NOTHING",
                       (incident_id, action, _dumps(args), reason, key, now, action_key,
                        attempt, namespace, now))
            return _decode(tx.one("SELECT * FROM approvals WHERE idempotency_key=?", (key,)),
                           ("args", "result"))

    def approval_by_key(self, key: str) -> dict | None:
        row = self.db.one("SELECT * FROM approvals WHERE idempotency_key=?", (key,))
        return _decode(row, ("args", "result")) if row else None

    def approval(self, approval_id: int) -> dict | None:
        row = self.db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
        return _decode(row, ("args", "result")) if row else None

    def approvals(self, status: str | None = None, limit: int = MAX_LIST) -> list[dict]:
        sql, args = "SELECT * FROM approvals", ()
        if status:
            sql, args = sql + " WHERE status=?", (status,)
        return [_decode(r, ("args", "result")) for r in self.db.query(
            sql + " ORDER BY id DESC LIMIT ?", (*args, _clamp(limit, MAX_LIST)))]

    def approvals_for(self, incident_id: str) -> list[dict]:
        return [_decode(r, ("args", "result")) for r in self.db.query(
            "SELECT * FROM approvals WHERE incident_id=? ORDER BY id DESC", (incident_id,))]

    def decide(self, approval_id: int, approve: bool, who, note: str | None = None,
               ttl_s: float | None = None, now: float | None = None) -> bool:
        """pending -> approved/rejected. False if it was not pending (idempotent repeat).

        `who` is the deciding Principal (a string is accepted for scripts and tests). With
        `ttl_s`, a pending row older than ttl_s, or one whose incident is resolved, becomes
        "expired" instead and False is returned."""
        now = now or time.time()
        subject, name = _actor(who)
        with self.db.transaction() as tx:
            if ttl_s is not None and self._expire_one(tx, approval_id, ttl_s, now):
                return False
            r = tx.execute("UPDATE approvals SET status=?, decided_at=?, decided_by=?, "
                           "decided_by_subject=?, decision_note=?, updated_at=? "
                           "WHERE id=? AND status='pending'",
                           ("approved" if approve else "rejected", now, name, subject, note,
                            now, approval_id))
            return r.rowcount == 1

    def _expire_one(self, tx, approval_id: int, ttl_s: float, now: float) -> bool:
        r = tx.execute(
            "UPDATE approvals SET status='expired', updated_at=?, decision_note=? "
            "WHERE id=? AND status='pending' AND (requested_at < ? OR incident_id IN "
            "(SELECT id FROM incidents WHERE status='resolved'))",
            (now, "expired before a decision", approval_id, now - ttl_s))
        return r.rowcount == 1

    def expire_approvals(self, ttl_s: float, now: float | None = None) -> list[dict]:
        """pending -> expired for rows older than ttl_s or whose incident is resolved."""
        now = now or time.time()
        with self.db.transaction() as tx:
            rows = tx.query("SELECT id, incident_id FROM approvals WHERE status='pending' AND "
                            "(requested_at < ? OR incident_id IN "
                            "(SELECT id FROM incidents WHERE status='resolved'))",
                            (now - ttl_s,))
            return [r for r in rows if self._expire_one(tx, r["id"], ttl_s, now)]

    def claim_for_execution(self, approval_id: int, executor: str | None = None) -> bool:
        """approved -> executing, exactly once (guards against double execution)."""
        now = time.time()
        r = self.db.execute("UPDATE approvals SET status='executing', started_at=?, executor=?, "
                            "updated_at=? WHERE id=? AND status='approved'",
                            (now, executor, now, approval_id))
        return r.rowcount == 1

    def finish_execution(self, approval_id: int, ok: bool | str, result: dict) -> bool:
        """executing -> succeeded | failed | unknown (`ok` may be a bool or the status)."""
        status = ok if isinstance(ok, str) else ("succeeded" if ok else "failed")
        if status not in ("succeeded", "failed", "unknown"):
            raise ValueError(f"not a final execution state: {status}")
        now = time.time()
        r = self.db.execute("UPDATE approvals SET status=?, result=?, finished_at=?, updated_at=? "
                            "WHERE id=? AND status='executing'",
                            (status, _dumps(result), now, now, approval_id))
        return r.rowcount == 1

    def recover_stuck_executions(self, timeout_s: float, now: float | None = None) -> list[dict]:
        """executing for longer than timeout_s -> unknown (a human must check the cluster)."""
        now = now or time.time()
        result = _dumps({"error": f"execution did not finish within {timeout_s:.0f}s; "
                                  "check the cluster before proposing it again"})
        with self.db.transaction() as tx:
            rows = tx.query("SELECT id, incident_id, action FROM approvals WHERE "
                            "status='executing' AND "
                            "COALESCE(started_at, decided_at, requested_at) < ?",
                            (now - timeout_s,))
            out = []
            for row in rows:
                r = tx.execute("UPDATE approvals SET status='unknown', result=?, finished_at=?, "
                               "updated_at=? WHERE id=? AND status='executing'",
                               (result, now, now, row["id"]))
                if r.rowcount == 1:
                    out.append(row)
            return out

    # ---------- tasks
    def add_task(self, incident_id: str, title: str, team: str, owner: str, due_at: float,
                 detail: str = "", now: float | None = None) -> dict:
        key = f"{incident_id}:{team}:{title}"
        with self.db.transaction() as tx:
            tx.execute("INSERT INTO tasks (incident_id, title, team, owner, due_at, status, "
                       "created_at, idempotency_key, detail) VALUES (?,?,?,?,?, 'open', ?,?,?) "
                       "ON CONFLICT (idempotency_key) DO NOTHING",
                       (incident_id, title, team, owner, due_at, now or time.time(), key,
                        detail))
            return tx.one("SELECT * FROM tasks WHERE idempotency_key=?", (key,))

    def task(self, task_id: int) -> dict | None:
        return self.db.one("SELECT * FROM tasks WHERE id=?", (task_id,))

    def tasks(self, incident_id: str | None = None, status: str | None = None,
              limit: int = MAX_LIST) -> list[dict]:
        sql, args, where = "SELECT * FROM tasks", [], []
        if incident_id:
            where.append("incident_id=?")
            args.append(incident_id)
        if status:
            where.append("status=?")
            args.append(status)
        if where:
            sql += " WHERE " + " AND ".join(where)
        return self.db.query(sql + " ORDER BY due_at, id LIMIT ?",
                             (*args, _clamp(limit, MAX_LIST)))

    def open_tasks_of_active_incidents(self) -> list[dict]:
        """Open tasks whose incident is not resolved (reminders stop once it is)."""
        return self.db.query(
            "SELECT t.* FROM tasks t LEFT JOIN incidents i ON i.id = t.incident_id "
            "WHERE t.status='open' AND (i.status IS NULL OR i.status <> 'resolved') "
            "ORDER BY t.due_at, t.id")

    def mark_task(self, task_id: int, column: str, now: float) -> bool:
        """Set reminded_at/escalated_at once (conditional: a second caller gets False)."""
        if column not in TASK_TIME_COLUMNS:
            raise ValueError(f"not a task time column: {column}")
        r = self.db.execute(f"UPDATE tasks SET {column}=? WHERE id=? AND {column} IS NULL",
                            (now, task_id))
        return r.rowcount == 1

    def complete_task(self, task_id: int, who=None, now: float | None = None) -> bool:
        """open -> done, once. False if it was already done (idempotent repeat)."""
        subject, name = _actor(who)
        r = self.db.execute("UPDATE tasks SET status='done', done_at=?, done_by=?, "
                            "done_by_subject=? WHERE id=? AND status='open'",
                            (now or time.time(), name, subject, task_id))
        return r.rowcount == 1

    def update_task(self, task_id: int, **fields) -> None:
        allowed = {"status", "owner", "team", "due_at", "detail", *TASK_TIME_COLUMNS}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"cannot update task columns {sorted(bad)}")
        cols = ", ".join(f"{k}=?" for k in fields)  # names come from the allow-list above
        self.db.execute(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))

    # ---------- notifications
    def add_notification(self, incident_id: str, channel: str, audience: str, body: str,
                         meta: dict | None = None, now: float | None = None) -> bool:
        key = f"{incident_id}:{channel}:{audience}"
        r = self.db.execute("INSERT INTO notifications (incident_id, channel, audience, body, "
                            "sent_at, idempotency_key, meta) VALUES (?,?,?,?,?,?,?) "
                            "ON CONFLICT (idempotency_key) DO NOTHING",
                            (incident_id, channel, audience, body, now or time.time(), key,
                             _dumps(meta or {})))
        return r.rowcount == 1

    def notifications(self, incident_id: str | None = None, limit: int = MAX_LIST) -> list[dict]:
        if incident_id:
            rows = self.db.query("SELECT * FROM notifications WHERE incident_id=? ORDER BY id",
                                 (incident_id,))
        else:
            rows = self.db.query("SELECT * FROM notifications ORDER BY id DESC LIMIT ?",
                                 (_clamp(limit, MAX_LIST),))
        return [_decode(r, ("meta",)) for r in rows]

    def recent_notifications(self, channel: str, since: float) -> list[dict]:
        return [_decode(r, ("meta",)) for r in self.db.query(
            "SELECT * FROM notifications WHERE channel=? AND sent_at >= ? ORDER BY id",
            (channel, since))]

    # ---------- durable work queue (alert events)
    def enqueue_event(self, ev: dict, source: str | None = None,
                      now: float | None = None) -> bool:
        """Store an alert event once per (incident id, event type). False if already stored."""
        now = now or time.time()
        key = f"{ev['incident_id']}:{ev['type']}"
        r = self.db.execute(
            "INSERT INTO alert_events (event_key, incident_id, event_type, payload, status, "
            "attempts, source, received_at, updated_at) VALUES (?,?,?,?, 'queued', 0, ?,?,?) "
            "ON CONFLICT (event_key) DO NOTHING",
            (key, ev["incident_id"], ev["type"], _dumps(ev), source, now, now))
        return r.rowcount == 1

    def lease_event(self, owner: str, lease_s: float, max_attempts: int = 3,
                    now: float | None = None) -> dict | None:
        """Take the oldest runnable event with a lease, or None.

        Runnable: queued, or running with an expired lease (its worker died), with attempts
        left, and no earlier unfinished event for the same incident (keeps opened -> closed
        order). PostgreSQL: FOR UPDATE SKIP LOCKED, so replicas never take the same row;
        SQLite: the write lock of BEGIN IMMEDIATE serialises callers."""
        now = now or time.time()
        lock = " FOR UPDATE SKIP LOCKED" if self.db.dialect == "postgres" else ""
        with self.db.transaction() as tx:
            row = tx.one(
                "SELECT e.id FROM alert_events e WHERE "
                "(e.status='queued' OR (e.status='running' AND e.lease_until < ?)) "
                "AND e.attempts < ? AND NOT EXISTS (SELECT 1 FROM alert_events p WHERE "
                "p.incident_id = e.incident_id AND p.id < e.id "
                "AND p.status IN ('queued', 'running')) ORDER BY e.id LIMIT 1" + lock,
                (now, max_attempts))
            if row is None:
                return None
            r = tx.execute("UPDATE alert_events SET status='running', lease_owner=?, "
                           "lease_until=?, attempts=attempts+1, updated_at=? WHERE id=? AND "
                           "(status='queued' OR (status='running' AND lease_until < ?))",
                           (owner, now + lease_s, now, row["id"], now))
            if r.rowcount != 1:
                return None
            return _decode(tx.one("SELECT * FROM alert_events WHERE id=?", (row["id"],)),
                           ("payload",))

    def finish_event(self, event_id: int, owner: str, status: str, result: str) -> bool:
        """running -> done | skipped (only by the lease owner)."""
        r = self.db.execute("UPDATE alert_events SET status=?, result=?, lease_owner=NULL, "
                            "lease_until=NULL, updated_at=? WHERE id=? AND status='running' "
                            "AND lease_owner=?", (status, result, time.time(), event_id, owner))
        return r.rowcount == 1

    def fail_event(self, event_id: int, owner: str, error: str, max_attempts: int) -> str:
        """After an error: back to queued for another attempt, or failed when none are left."""
        with self.db.transaction() as tx:
            row = tx.one("SELECT attempts FROM alert_events WHERE id=? AND status='running' "
                         "AND lease_owner=?", (event_id, owner))
            if row is None:
                return "lost_lease"
            status = "failed" if row["attempts"] >= max_attempts else "queued"
            tx.execute("UPDATE alert_events SET status=?, last_error=?, lease_owner=NULL, "
                       "lease_until=NULL, updated_at=? WHERE id=?",
                       (status, error[:1000], time.time(), event_id))
            return status

    def release_event(self, event_id: int, owner: str) -> bool:
        """Give a leased event back (graceful shutdown) without using up an attempt."""
        r = self.db.execute("UPDATE alert_events SET status='queued', lease_owner=NULL, "
                            "lease_until=NULL, attempts=CASE WHEN attempts > 0 THEN attempts - 1 "
                            "ELSE 0 END, updated_at=? WHERE id=? AND status='running' "
                            "AND lease_owner=?", (time.time(), event_id, owner))
        return r.rowcount == 1

    def event(self, event_id: int) -> dict | None:
        row = self.db.one("SELECT * FROM alert_events WHERE id=?", (event_id,))
        return _decode(row, ("payload",)) if row else None

    def events(self, limit: int = MAX_LIST) -> list[dict]:
        return [_decode(r, ("payload",)) for r in self.db.query(
            "SELECT * FROM alert_events ORDER BY id DESC LIMIT ?", (_clamp(limit, MAX_LIST),))]

    def work_queue_depth(self) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM alert_events "
                          "WHERE status IN ('queued', 'running')")
        return int(row["n"]) if row else 0


def _decode(row: dict, json_cols: tuple[str, ...]) -> dict:
    for c in json_cols:
        if row.get(c):
            row[c] = json.loads(row[c])
    return row
