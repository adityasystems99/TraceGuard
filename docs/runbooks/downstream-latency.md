# Downstream service latency rising

Symptom: frontend p99 latency climbs and TraceGuard ranks a downstream service first.
The frontend waits on its callees, so its latency rises whenever any service on the
call path is slow. Look for the deepest slow service.

## Steps
1. Check the ranking (`get_root_cause_ranking`) and the suspect's p95 latency
   (`traceguard_service_p95_ms{service="<svc>"}`) over the last 15 minutes.
2. Open the slowest traces for the suspect in Jaeger; note which span dominates.
3. Check pods: `kubectl get pods -l app=<svc>` (restarts, readiness) and
   `kubectl top pod -l app=<svc>` (CPU near the limit means saturation).
4. Check for a recent deploy or config change of the suspect.
5. Suggested actions (need approval, not tested as fixes): scale out the suspect if it is
   saturated; roll back if a deploy coincides with the start.
