"""Prometheus metrics of the incident agent (registered once, here; served at GET /metrics).

Kafka-level counters (messages, DLQ, consumer lag) live in traceguard.kafka_io and are reused.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

INCIDENTS = Counter("traceguard_incidents_total",
                    "Alert events processed by the agent, by outcome", ["event"])
INCIDENT_SECONDS = Histogram("traceguard_incident_processing_seconds",
                             "Time to process one alert event (investigation included)",
                             buckets=(0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600))
APPROVALS = Counter("traceguard_approvals_total", "Approval decisions recorded", ["verdict"])
APPROVAL_EXECUTIONS = Counter("traceguard_approval_executions_total",
                              "Approved actions executed, by result", ["action", "result"])
DB_ERRORS = Counter("traceguard_db_errors_total", "Database errors", ["op"])
CONSUMER_FAILURES = Counter("traceguard_agent_consumer_failures_total",
                            "Alert consumer problems (Kafka errors, DB writes, commits)",
                            ["reason"])
WORK_QUEUE_DEPTH = Gauge("traceguard_agent_work_queue_depth",
                         "Alert events waiting or running in the durable work queue")
