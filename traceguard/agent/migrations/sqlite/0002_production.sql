-- Production hardening: approval state machine, actor identity, durable work queue, indexes.

-- approvals: attempt counter (a failed/expired/unknown action may be proposed again), the
-- namespace it runs in, who decided (subject + name), timing and executor of the execution.
ALTER TABLE approvals ADD COLUMN action_key TEXT;
ALTER TABLE approvals ADD COLUMN attempt INTEGER NOT NULL DEFAULT 1;
ALTER TABLE approvals ADD COLUMN namespace TEXT;
ALTER TABLE approvals ADD COLUMN decided_by_subject TEXT;
ALTER TABLE approvals ADD COLUMN decision_note TEXT;
ALTER TABLE approvals ADD COLUMN started_at REAL;
ALTER TABLE approvals ADD COLUMN finished_at REAL;
ALTER TABLE approvals ADD COLUMN executor TEXT;
ALTER TABLE approvals ADD COLUMN updated_at REAL;
UPDATE approvals SET action_key = idempotency_key WHERE action_key IS NULL;
UPDATE approvals SET status = 'succeeded' WHERE status = 'executed';

-- audit_log: the authenticated actor and the HTTP request id of each row (NULL = the agent).
ALTER TABLE audit_log ADD COLUMN actor_subject TEXT;
ALTER TABLE audit_log ADD COLUMN actor_name TEXT;
ALTER TABLE audit_log ADD COLUMN request_id TEXT;

-- tasks: who completed a task and when.
ALTER TABLE tasks ADD COLUMN done_at REAL;
ALTER TABLE tasks ADD COLUMN done_by TEXT;
ALTER TABLE tasks ADD COLUMN done_by_subject TEXT;

-- alert_events: the durable work queue. One row per (incident id, event type), written before
-- the Kafka offset is committed; workers take rows with a lease so a crashed replica's work is
-- picked up again when the lease runs out.
CREATE TABLE alert_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_key TEXT NOT NULL UNIQUE,
  incident_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed', 'skipped')),
  attempts INTEGER NOT NULL DEFAULT 0,
  lease_owner TEXT,
  lease_until REAL,
  result TEXT,
  last_error TEXT,
  source TEXT,
  received_at REAL NOT NULL,
  updated_at REAL NOT NULL);

CREATE INDEX idx_alert_events_status ON alert_events (status, id);
CREATE INDEX idx_alert_events_incident ON alert_events (incident_id, id);
CREATE INDEX idx_audit_log_incident ON audit_log (incident_id, id);
CREATE INDEX idx_approvals_incident ON approvals (incident_id);
CREATE INDEX idx_approvals_status ON approvals (status);
CREATE INDEX idx_approvals_action_key ON approvals (action_key, attempt);
CREATE INDEX idx_tasks_status_due ON tasks (status, due_at);
CREATE INDEX idx_tasks_incident ON tasks (incident_id);
CREATE INDEX idx_notifications_incident ON notifications (incident_id, id);
CREATE INDEX idx_notifications_channel_sent ON notifications (channel, sent_at);
CREATE INDEX idx_incidents_opened ON incidents (opened_at);
