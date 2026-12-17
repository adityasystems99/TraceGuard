# CPU saturation

Symptom: a service's latency rises with load while errors stay low; its CPU is near the limit.

## Steps
1. `kubectl top pod -l app=<svc>` and compare with the CPU limit in the deployment.
2. Check whether traffic increased (frontend req/s) or a noisy neighbour shares the node.
3. Suggested actions (need approval, untested as a fix here): scale out the service; raise
   the CPU limit if the node has headroom.
