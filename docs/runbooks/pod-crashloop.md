# Pod crash or restart loop

Symptom: a service's pods restart, are OOMKilled, or are not ready; callers see errors and
latency spikes. Crashes give little warning in traces, so prediction is often impossible.

## Steps
1. `kubectl get pods -l app=<svc>` and `kubectl describe pod <pod>`: last termination reason
   (OOMKilled, Error), liveness/readiness probe failures.
2. `kubectl logs <pod> --previous` for the crash output.
3. Check recent deploys / config changes and resource limits.
4. Suggested actions (need approval): roll back a recent deploy; raise limits only after
   checking memory usage; scale out to reduce blast radius while investigating.
