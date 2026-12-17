# Frontend traffic drop

Symptom: frontend request rate falls below 40% of normal (an SLO condition): users cannot
reach the shop, or the load generator / ingress is broken.

## Steps
1. Check frontend pods: `kubectl get pods -l app=frontend` and their readiness.
2. Check the frontend service and port-forward / ingress path.
3. Check the load generator pod (in this demo it is the only traffic source).
4. Suggested actions (need approval): restart or scale the frontend if pods are unhealthy.
