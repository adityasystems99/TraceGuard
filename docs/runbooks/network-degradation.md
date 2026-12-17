# Network latency or packet loss

Symptom: calls into one service become slow or time out while that service's own CPU and
errors look normal; caller-side latency (`in_p95`) is much higher than its own span latency.

## Steps
1. Compare `in_p95` (callers' view) with `srv_p95` (the service's own spans) for the suspect.
2. Check timeouts / retries in callers' logs.
3. Check the node and CNI health (`kubectl get nodes`, `kubectl get events`).
4. Suggested actions (need approval): move traffic away (scale or reschedule pods); escalate
   to the platform team with the trace ids.
