# Postmortem: inc-1797496120

*Generated from the audit log (38 rows) and the agent's brief. Each line cites an audit row `[a<id>]` or evidence ids. Planner: deterministic.*

## Summary

- Severity SEV2. TraceGuard predicts a frontend SLO breach within the next minute (risk 1.3x the alert threshold, scorer mode model); top suspect recommendationservice. (`risk:1797496120`, `rank:inc-1797496120`)
- Likely root cause (agent): **recommendationservice**, confidence 0.375.
  - When the alert opened, the call-path ranking put recommendationservice first (its own robust z 3.69 on srv_p95; next: productcatalogservice z 1.95, checkoutservice z 1.59). (`rank:inc-1797496120`)
  - recommendationservice p95 latency inside the service: peak 620 ms, min 3.75 ms, last 28 ms over the last 15 min. (`promql:q1`)
  - recommendationservice p95 latency as seen by its callers, network included: peak 153 ms, min 20 ms, last 84 ms over the last 15 min. (`promql:q2`)
  - Slowest sampled trace took 2803.0 ms; its slowest span is frontend / GET (2803.0 ms). (`trace:a7eba685aefcc2a46b27a358f220f752`)
- Affected customers (estimate): 504, frontend requests per minute at alert time (a proxy for affected sessions; there is no customer database in this demo) (`risk:1797496120`)

## Timeline (UTC)

- 2026-12-17 08:29:10 UTC: agent investigation started (planner deterministic) [a1]
- 2026-12-17 08:29:10 UTC: first call to get_root_cause_ranking [a2]
- 2026-12-17 08:29:11 UTC: first call to get_risk [a4]
- 2026-12-17 08:29:13 UTC: first call to query_metrics [a6]
- 2026-12-17 08:29:15 UTC: first call to query_traces [a12]
- 2026-12-17 08:29:17 UTC: first call to search_logs [a14]
- 2026-12-17 08:29:17 UTC: first call to list_recent_deploys [a16]
- 2026-12-17 08:29:18 UTC: first call to k8s_describe [a18]
- 2026-12-17 08:29:18 UTC: first call to search_runbooks [a20]
- 2026-12-17 08:29:18 UTC: first call to get_service_owner [a22]
- 2026-12-17 08:29:18 UTC: verifier removed 0 claim(s) [a24]
- 2026-12-17 08:29:18 UTC: approval requested: scale_service {"replicas": 2, "service": "recommendationservice"} [a25]
- 2026-12-17 08:29:18 UTC: brief posted (11 tool calls) [a26]
- 2026-12-17 08:29:18 UTC: customer notice recorded (shoppers browsing products) [a27]
- 2026-12-17 08:29:18 UTC: customer notice recorded (all shoppers) [a28]
- 2026-12-17 08:29:18 UTC: task created: task 1 Investigate recommendationservice (SEV2) [a29]
- 2026-12-17 08:29:18 UTC: task created: task 2 Review the agent's pending approval requests [a30]
- 2026-12-17 08:29:18 UTC: task created: task 3 Answer customer tickets using the support draft [a31]
- 2026-12-17 08:30:56 UTC: task reminded: task 1 [a33]
- 2026-12-17 08:30:56 UTC: task reminded: task 2 [a34]
- 2026-12-17 08:30:56 UTC: task reminded: task 3 [a35]
- 2026-12-17 08:32:27 UTC: task escalated: task 1 [a36]
- 2026-12-17 08:32:27 UTC: task escalated: task 2 [a37]
- 2026-12-17 08:32:27 UTC: task escalated: task 3 [a38]
- 2026-12-17 08:32:50 UTC: incident closed (risk back under 0.5x the threshold for 3 windows)

## Actions

- scale_service {"replicas": 2, "service": "recommendationservice"}: **pending**. Reason: recommendationservice latency is the top anomaly; a second replica may absorb load if it is saturated (untested as a fix). Needs human approval.

## Removed by the evidence verifier

- none

## Open questions

- Was the agent's suspect the real cause? Confirm against the fault/change log; the agent's ranking is a heuristic.
- Suggested actions are suggestions; none is known to prevent this failure.

## Evidence

- `rank:inc-1797496120` (risk): ranking recorded when the alert opened: {"rule": "call-path", "at_alert": [{"service": "recommendationservice", "score": 3.69, "signal": "srv_p95"}, {"service": "productcatalogservice", "score": 1.95,
- `rank:now:1797496120` (risk): ranking now: [{"service": "recommendationservice", "score": 3.69, "signal": "srv_p95"}, {"service": "productcatalogservice", "score": 1.95, "signal": "srv_p95"}, {"service": "checkoutservice", "score"
- `risk:1797496120` (risk): {"window_start": 1797496120, "mode": "model", "failure_probability": 0.007555060088634491, "risk_ratio": 1.3305662875006021, "alert": true, "slo_breach_now": false, "frontend_p99_ms": 444.164428710937
- `promql:q1` (metric): {"promql": "traceguard_service_p95_ms{service=\"recommendationservice\"}", "minutes": 15, "series": [{"labels": {"__name__": "traceguard_service_p95_ms", "instance": "traceguard-api:8000", "job": "tra
- `promql:q2` (metric): {"promql": "traceguard_service_caller_p95_ms{service=\"recommendationservice\"}", "minutes": 15, "series": [{"labels": {"__name__": "traceguard_service_caller_p95_ms", "instance": "traceguard-api:8000
- `promql:q3` (metric): {"promql": "traceguard_frontend_p99_ms", "minutes": 15, "series": [{"labels": {"__name__": "traceguard_frontend_p99_ms", "instance": "traceguard-api:8000", "job": "traceguard-api"}, "points": 31, "las
- `trace:a7eba685aefcc2a46b27a358f220f752` (trace): {"trace_id": "a7eba685aefcc2a46b27a358f220f752", "duration_ms": 2803.0, "spans": 24, "error_spans": 0, "slowest_span": {"service": "frontend", "operation": "GET", "ms": 2803.0}}
- `trace:621ec513486afbec2153db5ed8d6f066` (trace): {"trace_id": "621ec513486afbec2153db5ed8d6f066", "duration_ms": 2697.7, "spans": 24, "error_spans": 0, "slowest_span": {"service": "frontend", "operation": "GET", "ms": 2697.7}}
- `trace:dc1ee4200a4afcf51e04e03fd96c6d7c` (trace): {"trace_id": "dc1ee4200a4afcf51e04e03fd96c6d7c", "duration_ms": 2682.2, "spans": 24, "error_spans": 0, "slowest_span": {"service": "frontend", "operation": "GET", "ms": 2682.2}}
- `trace:4a36647fd0e32e78541928cf9aed6043` (trace): {"trace_id": "4a36647fd0e32e78541928cf9aed6043", "duration_ms": 2645.9, "spans": 24, "error_spans": 0, "slowest_span": {"service": "frontend", "operation": "GET", "ms": 2645.9}}
- `trace:6bf48aebc3f66ada6d70b0d2aa1d9511` (trace): {"trace_id": "6bf48aebc3f66ada6d70b0d2aa1d9511", "duration_ms": 2608.9, "spans": 24, "error_spans": 0, "slowest_span": {"service": "frontend", "operation": "GET", "ms": 2608.9}}
- `k8s:pods/recommendationservice` (k8s): {"service": "recommendationservice", "pods": [{"name": "recommendationservice-f5bb946-28ltp", "phase": "Running", "restarts": 10, "last_termination": ["Error"], "last_restart_at": "2026-12-16T15:41:46
- `runbook:downstream-latency` (runbook): Downstream service latency rising
- `runbook:network-degradation` (runbook): Network latency or packet loss
- `owner:recommendationservice` (owner): {"service": "recommendationservice", "team": "discovery", "oncall": "discovery-oncall", "channel": "#team-discovery"}
