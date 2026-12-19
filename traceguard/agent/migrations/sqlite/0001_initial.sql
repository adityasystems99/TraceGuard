-- The schema the agent created before migrations existed (store.py SCHEMA), unchanged, so a
-- database made by an older version is recognised and baselined at version 1.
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
