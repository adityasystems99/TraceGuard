# Memory pressure or leak

Symptom: a service slows down over minutes, then may be OOMKilled. Traces show little until
the crash; memory metrics (not collected by TraceGuard yet) show it best.

## Steps
1. `kubectl top pod -l app=<svc>`; compare with the memory limit.
2. Look for OOMKilled in `kubectl describe pod`.
3. Suggested actions (need approval): restart/roll back to clear a leak; scale out to spread
   load while the owning team investigates.
