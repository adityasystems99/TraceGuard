"""Approval-gated actions: scale a service, roll back a deploy.

Nothing here runs on the agent's say-so. The agent can only *request* an action (a row in the
approvals table, status "pending"). A human with the operator role approves or rejects it in
the UI (or, later, a Slack button calls the same endpoint).

State machine (every arrow is a conditional UPDATE `WHERE id=? AND status=<from>`, so two
concurrent requests, even on two replicas, get exactly one winner):

    pending --approve--> approved --claim--> executing --> succeeded | failed | unknown
    pending --reject---> rejected
    pending --TTL passed or incident resolved--> expired

- Only the request that wins the approved -> executing claim runs kubectl, once. A repeated
  approve returns the current row (idempotent); it never runs the action again.
- Mutating kubectl calls are never retried and have their own circuit breaker. A call that
  times out is recorded as "unknown": the change may or may not have happened, so a human must
  check; it is never re-run automatically. Rows stuck in "executing" longer than
  TG_APPROVAL_EXEC_TIMEOUT_S (a crashed replica) become "unknown" too (the ticker does this).
- failed, unknown and expired rows do not block proposing the same action again (a new
  attempt); pending, approved, executing, succeeded and rejected do.
- Allow-list, enforced in code before any kubectl write (check_write_command): only
  `scale deployment/<service> --replicas=N` with 1 <= N <= TG_MAX_SCALE_REPLICAS (default 10)
  and `rollout undo deployment/<service> [--to-revision=R]`, only for the known services and
  only in namespaces listed in TG_ACTION_NAMESPACES (default "default").

These are reversible actions. Destructive ones (deleting data, forcing refunds) do not exist
as tools at all.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import uuid

from traceguard.agent.metrics import APPROVAL_EXECUTIONS, APPROVALS
from traceguard.agent.store import Store
from traceguard.data.dataset import SERVICES
from traceguard.settings import env_float, env_int, env_list

log = logging.getLogger("traceguard.agent.approvals")

ACTIONS = ("scale_service", "rollback_deploy")
FINAL_STATES = ("succeeded", "failed", "unknown")
# approve is consistent with these states (a repeat returns the row); reject with "rejected"
APPROVE_STATES = ("approved", "executing", *FINAL_STATES)
INSTANCE = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
_DEPLOY = re.compile(r"^(?:deploy|deployment)/([a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?)$")


class ExecutionTimeout(RuntimeError):
    """A mutating kubectl call did not finish in time: its effect is unknown."""


class NotAllowed(ValueError):
    """A kubectl write outside the allow-list."""


def max_replicas() -> int:
    return env_int("TG_MAX_SCALE_REPLICAS", 10)


def action_namespaces() -> list[str]:
    return env_list("TG_ACTION_NAMESPACES", "default")


def default_namespace() -> str:
    return os.environ.get("TG_NAMESPACE", "default").strip() or "default"


def approval_ttl_s() -> float:
    return env_float("TG_APPROVAL_TTL_S", 3600.0)


def exec_timeout_s() -> float:
    return env_float("TG_APPROVAL_EXEC_TIMEOUT_S", 120.0)


def validate(action: str, args: dict) -> str | None:
    """Return an error string if the request is not allowed, else None."""
    svc = args.get("service")
    if svc not in SERVICES:
        return f"unknown service {svc!r}"
    if action == "scale_service":
        r, top = args.get("replicas"), max_replicas()
        if not isinstance(r, int) or isinstance(r, bool) or not 1 <= r <= top:
            return f"replicas must be an integer 1..{top}"
    elif action == "rollback_deploy":
        rev = args.get("to_revision")
        if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool) or rev < 1):
            return "to_revision must be a positive integer or null (previous revision)"
    else:
        return f"action {action!r} is not an approval-gated tool"
    return None


def check_write_command(argv: list[str], namespace: str) -> None:
    """Raise NotAllowed unless argv is one of the two allowed kubectl writes in an allowed
    namespace. This is the last check before a mutating kubectl call runs."""
    if namespace not in action_namespaces():
        raise NotAllowed(f"namespace {namespace!r} is not in TG_ACTION_NAMESPACES")
    if len(argv) < 2:
        raise NotAllowed("not an allowed kubectl write")
    if argv[0] == "scale" and len(argv) == 3:
        target, flag = argv[1], argv[2]
        m = re.fullmatch(r"--replicas=(\d{1,3})", flag)
        if m is None or not 1 <= int(m.group(1)) <= max_replicas():
            raise NotAllowed(f"replicas must be 1..{max_replicas()}")
    elif argv[:2] == ["rollout", "undo"] and len(argv) in (3, 4):
        target = argv[2]
        if len(argv) == 4 and re.fullmatch(r"--to-revision=[1-9]\d{0,8}", argv[3]) is None:
            raise NotAllowed("bad --to-revision")
    else:
        raise NotAllowed(f"kubectl verb {argv[0]!r} is not an allowed write")
    m = _DEPLOY.match(target)
    if m is None or m.group(1) not in SERVICES:
        raise NotAllowed(f"target {target!r} is not a known service deployment")


def request(store: Store, incident_id: str, action: str, args: dict, reason: str) -> dict:
    """Create (or return the existing) pending approval. Never executes anything."""
    err = validate(action, args)
    if err:
        raise ValueError(err)
    return store.request_approval(incident_id, action, args, reason,
                                  namespace=default_namespace())


def kubectl_args(action: str, args: dict) -> list[str]:
    if action == "scale_service":
        return ["scale", f"deploy/{args['service']}", f"--replicas={args['replicas']}"]
    cmd = ["rollout", "undo", f"deploy/{args['service']}"]
    if args.get("to_revision"):
        cmd.append(f"--to-revision={args['to_revision']}")
    return cmd


def execute(store: Store, approval_id: int, backend, actor=None) -> dict:
    """Run an approved action at most once. Returns the approval row afterwards."""
    a = store.approval(approval_id)
    if a is None:
        raise KeyError(approval_id)
    if not store.claim_for_execution(approval_id, INSTANCE):
        # not approved (pending/rejected/expired), already running elsewhere, or finished
        return store.approval(approval_id)
    namespace = a.get("namespace") or default_namespace()
    argv = kubectl_args(a["action"], a["args"]) if a["action"] in ACTIONS else []
    err = validate(a["action"], a["args"])
    try:
        if err is None:
            check_write_command(argv, namespace)
    except NotAllowed as e:
        err = str(e)
    if err:
        status, result = "failed", {"error": err}
    else:
        try:
            out = backend.kubectl_write(argv, namespace=namespace)
            status, result = "succeeded", {"output": str(out).strip()[:500]}
        except ExecutionTimeout as e:
            status, result = "unknown", {"error": f"{e}"[:500],
                                         "note": "the change may or may not have been applied; "
                                                 "check the cluster"}
        except Exception as e:
            status, result = "failed", {"error": repr(e)[:500]}
    result["command"] = ["kubectl", "-n", namespace, *argv] if argv else []
    if not store.finish_execution(approval_id, status, result):
        log.error("approval was no longer executing when it finished",
                  extra={"approval_id": approval_id, "result": status})
    APPROVAL_EXECUTIONS.labels(a["action"], status).inc()
    row = store.approval(approval_id)
    store.audit(a["incident_id"], 0, "approval_executed", row, actor=actor)
    log.info("approved action executed", extra={"approval_id": approval_id,
                                                "action": a["action"], "result": status})
    return row


def decide(store: Store, approval_id: int, verdict: str, principal, backend,
           note: str | None = None) -> tuple[dict, str]:
    """Record a human decision and, for approve, execute the action (at most once).

    Returns (row, outcome) where outcome is "changed" (this call decided), "repeat" (the same
    verdict was already recorded: the current row is returned) or "conflict" (the row is in a
    state the verdict cannot apply to, e.g. reject after approve, or expired)."""
    a = store.approval(approval_id)
    if a is None:
        raise KeyError(approval_id)
    approve = verdict == "approve"
    changed = store.decide(approval_id, approve, principal, note=note, ttl_s=approval_ttl_s())
    if changed:
        APPROVALS.labels(verdict).inc()
        store.audit(a["incident_id"], 0, "approval_decision",
                    {"approval_id": approval_id, "verdict": verdict,
                     "by": getattr(principal, "name", principal),
                     "subject": getattr(principal, "subject", principal), "note": note},
                    actor=principal)
    row = store.approval(approval_id)
    if row["status"] == "expired" and a["status"] == "pending":
        store.audit(a["incident_id"], 0, "approval_expired",
                    {"approval_id": approval_id, "reason": "TTL passed or incident resolved"},
                    actor=principal)
    if approve and row["status"] == "approved":
        row = execute(store, approval_id, backend, actor=principal)
    if changed:
        return row, "changed"
    consistent = APPROVE_STATES if approve else ("rejected",)
    return row, ("repeat" if row["status"] in consistent else "conflict")
