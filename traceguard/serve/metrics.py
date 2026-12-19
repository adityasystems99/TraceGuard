"""Prometheus metrics of the inference service, defined once (default registry).

The names used by the Grafana dashboard and tests are kept as they were. Kafka metrics shared
with other services (consumer lag, messages consumed, dead-letter counts) live in
traceguard.kafka_io and HTTP metrics in traceguard.obs.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

# ---------- per-window prediction (existing names, used by Grafana) ----------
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
PUBLISHED = Gauge("traceguard_published_messages",
                  "Messages handed to the Kafka producer since start (kept for old dashboards; "
                  "use traceguard_published_total)", ["outcome"])
INFER = Histogram("traceguard_inference_seconds", "Model inference time per window",
                  buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0))

# ---------- production metrics (new) ----------
PREDICTION_LATENCY = Histogram(
    "traceguard_prediction_latency_seconds",
    "Time to turn one finished window into a prediction: features, scoring, alert policy and "
    "publishing (traceguard_inference_seconds is the scoring step alone)",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0))
WINDOW_ERRORS = Counter("traceguard_window_errors_total",
                        "Windows skipped or degraded because processing raised",
                        ["reason"])
MODEL_LOAD_FAILURES = Counter("traceguard_model_load_failures_total",
                              "Model bundle loads that failed verification or validation")
PIPELINE_STALLED = Gauge("traceguard_pipeline_stalled",
                         "1 when the span stream has been silent long enough that windows are "
                         "no longer emitted (Kafka or collector problem, not a shop outage)")
INPUT_DRIFT = Gauge("traceguard_input_drift_ratio",
                    "Share of scaled model inputs in the last window with |z| > 6")
PREDICTOR_ACTIVE = Gauge("traceguard_predictor_active",
                         "1 when this replica owns the spans partition and publishes predictions")
PUBLISHED_TOTAL = Counter("traceguard_published_total",
                          "Risk/alert messages by delivery outcome (ok = acknowledged by Kafka)",
                          ["topic", "result"])
KAFKA_ERRORS = Counter("traceguard_kafka_errors_total",
                       "Kafka client error events seen by the inference service",
                       ["component", "code"])
