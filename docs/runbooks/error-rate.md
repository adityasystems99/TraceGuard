# Error rate rising

Symptom: frontend or a downstream service returns errors (gRPC/HTTP failures) above normal.

## Steps
1. Find which service's error signal is highest (`top_signals`, `srv_err` / `in_err`).
2. Search that service's logs for error, exception, timeout, refused, unavailable.
3. Check whether its pods are restarting or not ready (`kubectl get pods -l app=<svc>`).
4. Check recent deploys / config changes; a bad deploy usually shows errors right after it.
5. Suggested actions (need approval): roll back a recent deploy; otherwise escalate to the
   owning team with the failing trace ids.
