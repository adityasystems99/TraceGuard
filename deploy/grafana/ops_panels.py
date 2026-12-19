"""Append the operations panels (HTTP, Kafka lag, DLQ, predictor, agent, database) to the
provisioned Grafana dashboard deploy/grafana/dashboards/traceguard.json.

Run after scripts/make_dashboard.py, which writes the original model panels (ids 1-14):
    python scripts/make_dashboard.py && python deploy/grafana/ops_panels.py
Idempotent: panels with id >= 100 are replaced. The Helm chart ships a copy of the JSON
(deploy/helm/traceguard/files/traceguard-dashboard.json); this script updates both.
Queries aggregate across replicas (sum/max by ...), so several pods do not double the lines.
"""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy/grafana/dashboards/traceguard.json"
CHART_COPY = ROOT / "deploy/helm/traceguard/files/traceguard-dashboard.json"
FIRST_OPS_ID = 100
TOP = 36  # first free row below the model panels

_spec = importlib.util.spec_from_file_location("make_dashboard", ROOT / "scripts/make_dashboard.py")
md = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(md)
target, series = md.target, md.series

NOT_PROBES = 'route!~"/healthz|/readyz|/metrics"'


def small_stat(pid, title, expr, x, mappings=None, steps=None, description=""):
    p = md.stat(pid, title, expr, x, 4, mappings=mappings, steps=steps)
    p["gridPos"] = {"x": x, "y": TOP + 1, "w": 4, "h": 4}
    p["description"] = description
    return p


def value_map(pairs):
    return [{"type": "value", "options": {
        str(v): {"text": text, "color": color, "index": i}
        for i, (v, text, color) in enumerate(pairs)}}]


def ops_panels():
    y = TOP + 5
    return [
        {"id": FIRST_OPS_ID, "type": "row", "title": "Operations: service health",
         "collapsed": False, "gridPos": {"x": 0, "y": TOP, "w": 24, "h": 1}, "panels": []},
        small_stat(101, "Scorer", "max(traceguard_fallback_mode)", 0,
                   mappings=value_map([(0, "Model", "green"), (1, "FALLBACK", "orange")])),
        small_stat(102, "Span pipeline", "max(traceguard_pipeline_stalled)", 4,
                   mappings=value_map([(0, "Flowing", "green"), (1, "STALLED", "red")])),
        small_stat(103, "Active predictors", "sum(traceguard_predictor_active)", 8,
                   steps=[{"color": "red", "value": None}, {"color": "green", "value": 1}],
                   description="Replicas that own the spans partition (expected: 1)."),
        small_stat(104, "API targets up", 'sum(up{job="traceguard-api"})', 12,
                   steps=[{"color": "red", "value": None}, {"color": "green", "value": 1}]),
        small_stat(105, "Agent queue depth", "max(traceguard_agent_work_queue_depth)", 16,
                   steps=[{"color": "green", "value": None}, {"color": "orange", "value": 20}]),
        small_stat(106, "DLQ messages (1h)", "sum(increase(traceguard_dlq_messages_total[1h]))", 20,
                   steps=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]),
        series(107, "HTTP requests by service and status", [
            target("sum by (service, status) (rate(traceguard_http_requests_total[5m]))",
                   "{{service}} {{status}}")], 0, y, 12, 8, unit="reqps"),
        series(108, "HTTP p95 latency (excluding probes and /metrics)", [
            target("histogram_quantile(0.95, sum by (le, service) "
                   f"(rate(traceguard_http_request_duration_seconds_bucket{{{NOT_PROBES}}}[5m])))",
                   "{{service}}")], 12, y, 12, 8, unit="s"),
        series(109, "Kafka consumer lag (messages)", [
            target("max by (component, topic) (traceguard_kafka_consumer_lag)",
                   "{{component}} {{topic}}")], 0, y + 8, 12, 8),
        series(110, "Kafka messages consumed by result", [
            target("sum by (component, topic, result) (rate(traceguard_kafka_messages_total[5m]))",
                   "{{component}} {{topic}} {{result}}")], 12, y + 8, 12, 8, unit="cps"),
        series(111, "Dead-lettered messages and skipped windows (per 5 min)", [
            target("sum by (component, reason) (increase(traceguard_dlq_messages_total[5m]))",
                   "DLQ {{component}} {{reason}}", "A"),
            target("sum by (component) (increase(traceguard_dlq_failures_total[5m]))",
                   "DLQ write failed {{component}}", "B"),
            target("sum by (reason) (increase(traceguard_window_errors_total[5m]))",
                   "window error {{reason}}", "C")], 0, y + 16, 12, 8),
        series(112, "Published to Kafka by result (per 5 min)", [
            target("sum by (topic, result) (increase(traceguard_published_total[5m]))",
                   "{{topic}} {{result}}", "A"),
            target("sum(increase(traceguard_model_load_failures_total[5m]))",
                   "model load failures", "B")], 12, y + 16, 12, 8),
        series(113, "Agent: incidents and approvals (per 5 min)", [
            target("sum by (event) (increase(traceguard_incidents_total[5m]))",
                   "incident {{event}}", "A"),
            target("sum by (verdict) (increase(traceguard_approvals_total[5m]))",
                   "approval {{verdict}}", "B"),
            target("sum by (action, result) (increase(traceguard_approval_executions_total[5m]))",
                   "execution {{action}} {{result}}", "C")], 0, y + 24, 12, 8),
        series(114, "Agent: investigation time p95 and work queue", [
            target("histogram_quantile(0.95, sum by (le) "
                   "(rate(traceguard_incident_processing_seconds_bucket[15m])))",
                   "investigation p95 (s)", "A"),
            target("max(traceguard_agent_work_queue_depth)", "queue depth", "B")],
            12, y + 24, 12, 8),
        series(115, "Database errors by operation (per 5 min)", [
            target("sum by (op) (increase(traceguard_db_errors_total[5m]))", "{{op}}")],
            0, y + 32, 12, 8),
        series(116, "Agent consumer failures (per 5 min)", [
            target("sum by (reason) (increase(traceguard_agent_consumer_failures_total[5m]))",
                   "{{reason}}")], 12, y + 32, 12, 8),
    ]


def main():
    d = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    d["panels"] = [p for p in d["panels"] if p["id"] < FIRST_OPS_ID] + ops_panels()
    text = json.dumps(d, indent=2)
    for out in (DASHBOARD, CHART_COPY):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8", newline="\n")
        print("wrote", out)


if __name__ == "__main__":
    main()
