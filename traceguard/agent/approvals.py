"""Approval-gated actions: scale a service, roll back a deploy.

Nothing here runs on the agent's say-so. The agent can only *request* an action (a row in the
approvals table, status "pending"). A human approves or rejects it in the UI (or, later, a
Slack button calls the same endpoint). Only `execute()` runs kubectl, and only for a row that
is "approved"; it moves the row to "executing" first with a conditional UPDATE, so a double
click or a retried request can never run the action twice. Rejected rows are never executed.

These are reversible actions. Destructive ones (deleting data, forcing refunds) do not exist
as tools at all.
"""

from __future__ import annotations

from traceguard.agent.store import Store
from traceguard.data.dataset import SERVICES

MAX_REPLICAS = 5


def validate(action: str, args: dict) -> str | None:
    """Return an error string if the request is not allowed, else None."""
    svc = args.get("service")
    if svc not in SERVICES:
        return f"unknown service {svc!r}"
    if action == "scale_service":
        r = args.get("replicas")
        if not isinstance(r, int) or not 1 <= r <= MAX_REPLICAS:
            return f"replicas must be an integer 1..{MAX_REPLICAS}"
    elif action == "rollback_deploy":
        rev = args.get("to_revision")
        if rev is not None and (not isinstance(rev, int) or rev < 1):
            return "to_revision must be a positive integer or null (previous revision)"
    else:
        return f"action {action!r} is not an approval-gated tool"
    return None


def request(store: Store, incident_id: str, action: str, args: dict, reason: str) -> dict:
    """Create (or return the existing) pending approval. Never executes anything."""
    err = validate(action, args)
    if err:
        raise ValueError(err)
    return store.request_approval(incident_id, action, args, reason)


def kubectl_args(action: str, args: dict) -> list[str]:
    if action == "scale_service":
        return ["scale", f"deploy/{args['service']}", f"--replicas={args['replicas']}"]
    cmd = ["rollout", "undo", f"deploy/{args['service']}"]
    if args.get("to_revision"):
        cmd.append(f"--to-revision={args['to_revision']}")
    return cmd


def execute(store: Store, approval_id: int, backend) -> dict:
    """Run an approved action exactly once. Returns the approval row afterwards."""
    a = store.approval(approval_id)
    if a is None:
        raise KeyError(approval_id)
    if not store.claim_for_execution(approval_id):
        return a  # not approved (pending/rejected) or already executed: do nothing
    err = validate(a["action"], a["args"])
    if err:
        store.finish_execution(approval_id, False, {"error": err})
    else:
        try:
            out = backend.kubectl(kubectl_args(a["action"], a["args"]))
            store.finish_execution(approval_id, True, {"output": out.strip()[:500]})
        except Exception as e:
            store.finish_execution(approval_id, False, {"error": repr(e)[:500]})
    store.audit(a["incident_id"], 0, "approval_executed", store.approval(approval_id))
    return store.approval(approval_id)
