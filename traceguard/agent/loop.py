"""Run one incident investigation end to end.

run_incident(alert):
  1. open the incident (idempotent: a re-delivered alert is ignored, unless the earlier
     investigation never produced a brief, e.g. the process crashed: then it runs again)
  2. investigate with the configured planner (LLM or deterministic), within hard limits
  3. on any LLM failure (refusal, invalid output twice, limits, API error) fall back to the
     deterministic planner with its own small budget, and say so in the brief's notes
  4. verify: drop every claim that does not cite evidence gathered in this incident
  5. store the brief, request approval for proposed scale/rollback actions (never execute)
  6. post the brief (UI + log; a Slack adapter can be plugged in)
Every step lands in the audit log.
"""

from __future__ import annotations

import logging
import time

from traceguard.agent import approvals
from traceguard.agent.brief import IncidentBrief, verify
from traceguard.agent.planners import DeterministicPlanner
from traceguard.agent.store import Store
from traceguard.agent.tools import Limits, Toolbox, fallback_limits

log = logging.getLogger("traceguard.agent")


class LocalNotifier:
    """Owner's choice: no Slack. Briefs go to the notifications table (shown in the UI) and to
    the JSON log. A Slack notifier would implement the same post_brief() method."""

    def __init__(self, store: Store):
        self.store = store

    def post_brief(self, brief: IncidentBrief) -> None:
        text = (f"[{brief.severity}] {brief.incident_id}: {brief.summary.text} "
                f"Likely root cause: {brief.likely_root_cause.service} "
                f"(confidence {brief.confidence:.2f}, planner {brief.planner}).")
        self.store.add_notification(brief.incident_id, "ui:#incidents", "on-call", text,
                                    {"severity": brief.severity})
        log.info("incident brief posted", extra={"incident_id": brief.incident_id,
                                                 "severity": brief.severity,
                                                 "root_cause": brief.likely_root_cause.service})


def run_incident(alert: dict, store: Store, backend, planner=None, limits: Limits | None = None,
                 notifier=None) -> IncidentBrief | None:
    iid = alert["incident_id"]
    retrying = False
    if not store.open_incident(iid, alert):
        if not store.needs_investigation(iid):
            log.info("duplicate alert ignored", extra={"incident_id": iid})
            return None
        retrying = True  # opened earlier, but that investigation never finished
    planner = planner or DeterministicPlanner()
    tb = Toolbox(backend=backend, store=store, incident_id=iid, alert=alert,
                 limits=limits or Limits())
    if retrying:
        tb.audit("decision", {"event": "investigation_retry",
                              "reason": "incident has no brief from an earlier attempt"})
    tb.audit("decision", {"event": "investigation_started", "planner": planner.name,
                          "limits": vars(tb.limits)})
    notes: list[str] = []
    draft, used = None, planner.name
    try:
        draft = planner.run(tb)
    except Exception as e:  # refusal, invalid output, limits, API errors -> safe fallback
        if isinstance(planner, DeterministicPlanner):
            raise
        notes.append(f"LLM planner failed ({type(e).__name__}: {str(e)[:200]}); the "
                     "deterministic planner produced this brief.")
        tb.audit("decision", {"event": "planner_fallback", "error": repr(e)[:500]})
    if draft is None:
        used = "deterministic"
        tb.limits, tb.calls, tb.started = fallback_limits(), 0, time.monotonic()
        draft = DeterministicPlanner().run(tb)
    if used == "deterministic":
        notes.append("Planner: deterministic rules (no LLM). Confidence is the ranking rule's "
                     "top-1 accuracy on dev-period incidents (results/full/rootcause_rules.json): "
                     "a base rate for this rule, not a probability for this incident.")
    clean, removed = verify(draft, tb.evidence)
    tb.audit("verifier", {"removed": removed, "kept_root_cause": clean.likely_root_cause.service})
    brief = IncidentBrief(**clean.model_dump(), incident_id=iid, planner=used,
                          evidence=list(tb.evidence.values()), removed_claims=removed,
                          notes=notes)
    store.set_brief(iid, brief.model_dump(), used)
    for a in brief.recommended_actions:
        if a.action in ("scale_service", "rollback_deploy"):
            args = {"service": a.service}
            if a.action == "scale_service":
                args["replicas"] = a.replicas
            else:
                args["to_revision"] = a.to_revision
            try:
                row = approvals.request(store, iid, a.action, args, a.reason)
                tb.audit("approval_requested", {"approval_id": row["id"], "action": a.action,
                                                "args": args})
            except ValueError as e:
                tb.audit("decision", {"event": "action_rejected_by_validation",
                                      "error": str(e)})
    (notifier or LocalNotifier(store)).post_brief(brief)
    tb.audit("decision", {"event": "brief_posted", "tool_calls": tb.calls,
                          "tokens": tb.tokens})
    return brief
