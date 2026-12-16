"""Generate the provisioned Grafana dashboard (deploy/grafana/dashboards/traceguard.json)."""

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prometheus"}


def target(expr, legend, ref="A", fmt=None, instant=False):
    t = {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": ref}
    if fmt:
        t["format"] = fmt
    if instant:
        t["instant"] = True
        t["range"] = False
    return t


def stat(pid, title, expr, x, w, unit="none", steps=None, mappings=None, decimals=None):
    defaults = {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps or [
        {"color": "green", "value": None}]}, "mappings": mappings or []}
    if decimals is not None:
        defaults["decimals"] = decimals
    return {"id": pid, "type": "stat", "title": title, "datasource": DS,
            "gridPos": {"x": x, "y": 0, "w": w, "h": 5},
            "targets": [target(expr, title)],
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"colorMode": "background", "graphMode": "none", "textMode": "value",
                        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}}


def series(pid, title, targets, x, y, w, h, unit="none", step=False, overrides=None,
           description="", log=False):
    custom = {"lineWidth": 2, "fillOpacity": 10, "showPoints": "never", "spanNulls": True}
    if log:
        custom["scaleDistribution"] = {"type": "log", "log": 10}
    if step:
        custom["lineInterpolation"] = "stepAfter"
    return {"id": pid, "type": "timeseries", "title": title, "description": description,
            "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": targets,
            "fieldConfig": {"defaults": {"unit": unit, "custom": custom},
                            "overrides": overrides or []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom"},
                        "tooltip": {"mode": "multi"}}}


def dashed(name, color):
    return {"matcher": {"id": "byName", "options": name}, "properties": [
        {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
        {"id": "color", "value": {"mode": "fixed", "fixedColor": color}},
        {"id": "custom.fillOpacity", "value": 0}]}


def fixed(name, color):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]}


ok_alert = [{"type": "value", "options": {
    "0": {"text": "OK", "color": "green", "index": 0},
    "1": {"text": "ALERT", "color": "red", "index": 1}}}]
ok_breach = [{"type": "value", "options": {
    "0": {"text": "Within SLO", "color": "green", "index": 0},
    "1": {"text": "SLO BREACHED", "color": "red", "index": 1}}}]

panels = [
    # Risk relative to the alert threshold, so the colours stay right after any retrain
    # (the threshold is chosen on cross-validation and can be far from 0.5).
    stat(1, "Failure risk (x alert threshold)",
         "traceguard_failure_probability / traceguard_alert_threshold", 0, 6, decimals=1,
         steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.5},
                {"color": "red", "value": 1}]),
    stat(2, "TraceGuard alert", "traceguard_alert", 6, 4, mappings=ok_alert),
    stat(3, "Frontend SLO", "traceguard_slo_breach", 10, 4, mappings=ok_breach),
    stat(4, "Frontend p99", "traceguard_frontend_p99_ms", 14, 4, unit="ms"),
    stat(5, "Frontend req/s", "traceguard_frontend_rps", 18, 3, decimals=1),
    stat(6, "Inference p95", "histogram_quantile(0.95, sum(rate(traceguard_inference_seconds_bucket"
         "[5m])) by (le))", 21, 3, unit="s"),
    series(7, "Early warning: alert vs actual SLO breach", [
        target("traceguard_alert", "TraceGuard alert", "A"),
        target("traceguard_slo_breach", "Actual SLO breach", "B")], 0, 5, 12, 8, step=True,
        overrides=[fixed("TraceGuard alert", "orange"), fixed("Actual SLO breach", "red")],
        description="The orange step should rise before the red one: that gap is the warning."),
    series(8, "Failure probability vs alert threshold", [
        target("traceguard_failure_probability", "failure probability", "A"),
        target("traceguard_alert_threshold", "alert threshold", "B")], 12, 5, 12, 8,
        unit="percentunit", log=True, overrides=[dashed("alert threshold", "red")],
        description="Log scale: the model's raw probabilities are small; what matters is "
                    "crossing the dashed threshold."),
    series(9, "Frontend p99 latency vs SLO", [
        target("traceguard_frontend_p99_ms", "frontend p99", "A"),
        target("traceguard_slo_p99_ms", "SLO", "B")], 0, 13, 12, 8, unit="ms",
        overrides=[dashed("SLO", "red")]),
    series(10, "Per-service p95 latency", [
        target("traceguard_service_p95_ms", "{{service}}", "A")], 12, 13, 12, 8, unit="ms"),
    series(11, "Frontend error rate and traffic", [
        target("traceguard_frontend_error_rate", "error rate", "A"),
        target("traceguard_frontend_rps", "req/s", "B")], 0, 21, 12, 7),
    {"id": 13, "type": "bargauge", "title": "Per-service risk (abnormality z-score, last window)",
     "datasource": DS, "gridPos": {"x": 0, "y": 28, "w": 12, "h": 8},
     "targets": [target("traceguard_service_risk", "{{service}}", "A", instant=True)],
     "options": {"orientation": "horizontal", "displayMode": "basic",
                 "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
     "fieldConfig": {"defaults": {"min": 0, "max": 10, "unit": "none", "thresholds": {
         "mode": "absolute", "steps": [{"color": "green", "value": None},
                                       {"color": "orange", "value": 3},
                                       {"color": "red", "value": 6}]}}, "overrides": []}},
    series(14, "Estimated time to failure while alerting (s)", [
        target("traceguard_estimated_seconds_to_failure >= 0", "estimated seconds to failure",
               "A")], 12, 28, 12, 8, unit="s",
        description="Shown only while the alert is active; a rough model estimate."),
    {"id": 12, "type": "table", "title": "Suggested mitigation (suggestion only, not automatic)",
     "datasource": DS, "gridPos": {"x": 12, "y": 21, "w": 12, "h": 7},
     "targets": [target("traceguard_suspect_service == 1", "", "A", fmt="table", instant=True)],
     "transformations": [{"id": "organize", "options": {
         "excludeByName": {"Time": True, "Value": True, "__name__": True, "instance": True,
                           "job": True},
         "indexByName": {"service": 0, "symptom": 1, "suggestion": 2}}}],
     "options": {"showHeader": True}, "fieldConfig": {"defaults": {}, "overrides": []}},
]

dashboard = {
    "uid": "traceguard", "title": "TraceGuard: early failure warning", "editable": True,
    "schemaVersion": 39, "version": 1, "refresh": "5s",
    "time": {"from": "now-30m", "to": "now"}, "timezone": "browser", "tags": ["traceguard"],
    "panels": panels, "templating": {"list": []}, "annotations": {"list": []},
}

if __name__ == "__main__":
    out = Path(__file__).resolve().parents[1] / "deploy/grafana/dashboards/traceguard.json"
    out.write_text(json.dumps(dashboard, indent=2), encoding="utf-8")
    print("wrote", out)
