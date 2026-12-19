"""What happens around an incident once the agent has written its brief.

  customer_notices   one short notice per affected customer segment (template by default, an
                     LLM writer is optional), rate-limited per segment, never claiming a cause
                     or a fix
  team_tasks         tasks for the owning teams with due times set by severity
  check_tasks        reminders at half the due time, escalation when a task is overdue
  support_draft      a reply template for support agents (a draft: nobody is emailed)
  postmortem         markdown built only from the audit log and the brief; every line cites an
                     audit row or an evidence id

Notices and drafts are recorded in the notifications table (shown in the UI); there is no email,
SMS or Slack delivery in this demo (owner's choice). Every workflow step is audited.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from traceguard.agent.store import Store

ROOT = Path(__file__).resolve().parents[2]

# Which shoppers notice a slow service, in plain words (Online Boutique's user journeys).
SEGMENTS = {
    "frontend": ("all shoppers", "the store may load slowly or fail to load"),
    "productcatalogservice": ("shoppers browsing products", "product pages may load slowly"),
    "currencyservice": ("all shoppers", "prices and checkout may load slowly"),
    "cartservice": ("shoppers using their cart", "adding to or viewing the cart may be slow"),
    "checkoutservice": ("shoppers checking out", "placing an order may be slow or fail"),
    "paymentservice": ("shoppers checking out", "payment may be slow or fail"),
    "shippingservice": ("shoppers checking out", "shipping quotes may be slow"),
    "emailservice": ("shoppers who just ordered", "order confirmation emails may be delayed"),
    "recommendationservice": ("shoppers browsing products", "recommendations may be missing"),
    "adservice": ("shoppers browsing products", "ads may be missing"),
}
DUE_S = {"SEV1": 15 * 60, "SEV2": 60 * 60, "SEV3": 4 * 3600}


def due_seconds(sev: str) -> float:
    """Due time per severity; TG_TASK_DUE_S="900,3600,14400" (SEV1,SEV2,SEV3) overrides it,
    e.g. to watch an escalation happen during a short demo."""
    env = os.environ.get("TG_TASK_DUE_S")
    if env:
        return dict(zip(("SEV1", "SEV2", "SEV3"), map(float, env.split(",")), strict=True))[sev]
    return DUE_S[sev]
ESCALATION = os.environ.get("TG_ESCALATION_CONTACT", "incident-commander")
NOTICE_CHANNEL = "status-page"


def owners() -> dict:
    return yaml.safe_load((ROOT / "deploy" / "ownership.yaml").read_text(encoding="utf-8"))


def owner_of(service: str) -> dict:
    o = owners()
    return o["services"].get(service, o["default"])


def team_channel(team: str) -> str:
    o = owners()
    for v in [*o["services"].values(), o["default"]]:
        if v["team"] == team:
            return v["channel"]
    return f"team:{team}"


def _ts(t: float | None) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d %H:%M:%S UTC") if t else "-"


# ---------------------------------------------------------------- customer notices
class Notice(BaseModel):
    """What an LLM notice writer must return; validated before anything is recorded."""
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=20, max_length=400)


FORBIDDEN = ("fixed", "resolved", "guarantee", "root cause", "caused by", "will not happen")


def template_notice(segment: str, impact: str, incident_id: str) -> str:
    return (f"We are seeing degraded performance for {segment}: {impact}. Our engineers are "
            f"investigating. We will post an update within 30 minutes. (ref {incident_id})")


def check_notice(body: str, incident_id: str) -> str:
    """Validate an LLM-written notice: shape, reference, and no claims of cause or fix."""
    n = Notice(body=body)
    low = n.body.lower()
    if incident_id not in n.body:
        raise ValueError("notice must include the incident reference")
    bad = [w for w in FORBIDDEN if w in low]
    if bad:
        raise ValueError(f"notice must not claim a cause or a fix: {bad}")
    return n.body


def customer_notices(brief: dict, store: Store, now: float | None = None, writer=None,
                     min_interval_s: float | None = None) -> list[dict]:
    """Record one notice per affected segment (SEV1/SEV2 only), rate-limited per segment.

    writer(segment, impact, incident_id) -> str is optional (an LLM); its text is validated
    with check_notice, retried once, and replaced by the template if it fails twice."""
    now = now or time.time()
    iid = brief["incident_id"]
    interval = min_interval_s if min_interval_s is not None else float(
        os.environ.get("TG_NOTICE_MIN_INTERVAL_S", "1800"))
    out: list[dict] = []
    if brief["severity"] not in ("SEV1", "SEV2"):
        store.audit(iid, 0, "workflow", {"event": "notices_skipped",
                                         "reason": f"severity {brief['severity']}"})
        return out
    services = [brief["likely_root_cause"]["service"], *brief["blast_radius"]]
    segments: dict[str, str] = {}
    for s in services:
        if s in SEGMENTS:
            seg, impact = SEGMENTS[s]
            segments.setdefault(seg, impact)
    recent = store.recent_notifications(NOTICE_CHANNEL, now - interval)
    evidence = brief["summary"]["evidence"]
    for seg, impact in segments.items():
        if any(n["audience"] == seg for n in recent):
            store.audit(iid, 0, "workflow", {"event": "notice_rate_limited", "audience": seg})
            out.append({"audience": seg, "status": "rate_limited"})
            continue
        body, how = template_notice(seg, impact, iid), "template"
        if writer is not None:
            for attempt in range(2):
                try:
                    body, how = check_notice(writer(seg, impact, iid), iid), "llm"
                    break
                except (ValidationError, ValueError) as e:
                    store.audit(iid, 0, "workflow", {"event": "notice_invalid",
                                                     "attempt": attempt + 1, "error": str(e)})
        sent = store.add_notification(iid, NOTICE_CHANNEL, seg, body,
                                      {"writer": how, "evidence": evidence}, now=now)
        store.audit(iid, 0, "workflow", {"event": "notice_recorded" if sent else "notice_dup",
                                         "audience": seg, "writer": how})
        out.append({"audience": seg, "status": "recorded" if sent else "duplicate",
                    "writer": how, "body": body})
    return out


def llm_notice_writer(client=None, model: str | None = None):
    """Notice writer backed by Claude (only used when TG_WORKFLOW_LLM=1)."""
    def write(segment: str, impact: str, incident_id: str) -> str:
        nonlocal client
        if client is None:
            import anthropic

            client = anthropic.Anthropic(timeout=30.0, max_retries=2)
        resp = client.beta.messages.create(
            model=model or os.environ.get("LLM_MODEL", "claude-opus-5-5"), max_tokens=2000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": {
                "type": "object", "properties": {"body": {"type": "string"}},
                "required": ["body"], "additionalProperties": False}}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[{"role": "user", "content":
                       f"Write a calm 1-2 sentence status-page notice for {segment}: {impact}. "
                       f"Say engineers are investigating and an update follows within 30 "
                       f"minutes. Do not name a cause and do not promise a fix. End with "
                       f"'(ref {incident_id})'."}])
        if resp.stop_reason != "end_turn":
            raise ValueError(f"LLM stopped with {resp.stop_reason}")
        text = next(b.text for b in resp.content if b.type == "text")
        return json.loads(text)["body"]
    return write


# ---------------------------------------------------------------- team tasks
def team_tasks(brief: dict, store: Store, now: float | None = None) -> list[dict]:
    """Tasks for the owning teams; due times from severity. Idempotent per incident/team/title."""
    now = now or time.time()
    iid, sev = brief["incident_id"], brief["severity"]
    due = now + due_seconds(sev)
    svc = brief["likely_root_cause"]["service"]
    before = {t["id"] for t in store.tasks(iid)}
    made = []
    if svc != "unknown":
        o = owner_of(svc)
        made.append(store.add_task(iid, f"Investigate {svc} ({sev})", o["team"], o["oncall"], due,
                                   brief["summary"]["text"], now=now))
    else:
        o = owners()["default"]
        made.append(store.add_task(iid, f"Find the root cause ({sev}, agent: unknown)",
                                   o["team"], o["oncall"], due, brief["summary"]["text"],
                                   now=now))
    if any(a["action"] in ("scale_service", "rollback_deploy")
           for a in brief["recommended_actions"]):
        made.append(store.add_task(iid, "Review the agent's pending approval requests",
                                   o["team"], o["oncall"], due, now=now))
    if sev in ("SEV1", "SEV2"):
        made.append(store.add_task(iid, "Answer customer tickets using the support draft",
                                   "support", "support-oncall", due, now=now))
    for t in made:
        if t["id"] in before:
            continue
        store.audit(iid, 0, "workflow", {"event": "task_created", "task_id": t["id"],
                                         "title": t["title"], "team": t["team"],
                                         "due_at": t["due_at"]})
    return made


def check_tasks(store: Store, now: float | None = None) -> list[dict]:
    """Remind at half the due time, escalate once overdue. Safe to call repeatedly, and from
    several replicas: each reminder/escalation is claimed with a conditional UPDATE first.
    Tasks of resolved incidents get no more reminders."""
    now = now or time.time()
    events = []
    for t in store.open_tasks_of_active_incidents():
        half = t["created_at"] + (t["due_at"] - t["created_at"]) / 2
        if now >= t["due_at"] and not t["escalated_at"]:
            if not store.mark_task(t["id"], "escalated_at", now):
                continue  # another replica got there first
            body = (f"ESCALATION: '{t['title']}' for {t['incident_id']} is overdue (due "
                    f"{_ts(t['due_at'])}, owner {t['owner']}, team {t['team']}).")
            store.add_notification(t["incident_id"], f"escalation:{ESCALATION}",
                                   f"task-{t['id']}", body, {"task_id": t["id"]}, now=now)
            kind = "task_escalated"
        elif now >= half and not t["reminded_at"] and not t["escalated_at"]:
            if not store.mark_task(t["id"], "reminded_at", now):
                continue
            ch = team_channel(t["team"])
            body = f"Reminder: '{t['title']}' for {t['incident_id']} is due {_ts(t['due_at'])}."
            store.add_notification(t["incident_id"], ch, f"task-{t['id']}", body,
                                   {"task_id": t["id"]}, now=now)
            kind = "task_reminded"
        else:
            continue
        store.audit(t["incident_id"], 0, "workflow", {"event": kind, "task_id": t["id"]})
        events.append({"event": kind, "task_id": t["id"], "incident_id": t["incident_id"]})
    return events


def complete_task(store: Store, task_id: int, by) -> dict | None:
    """Mark a task done once. `by` is the Principal (or a name in scripts/tests); the audit row
    records its subject and name. A repeat changes nothing and returns the current row."""
    t = store.task(task_id)
    if t is None:
        return None
    if store.complete_task(task_id, by):
        store.audit(t["incident_id"], 0, "workflow",
                    {"event": "task_done", "task_id": task_id,
                     "by": getattr(by, "name", by)}, actor=by)
    return store.task(task_id)


# ---------------------------------------------------------------- support draft
def support_draft(brief: dict, store: Store) -> str:
    """A reply template for support agents. Recorded as a draft; nobody is contacted."""
    iid = brief["incident_id"]
    svc = brief["likely_root_cause"]["service"]
    seg, impact = SEGMENTS.get(svc, SEGMENTS["frontend"])
    body = ("Hi {customer_name},\n\nThanks for letting us know. We are aware that " + impact
            + " right now and our engineers are working on it. You do not need to do anything; "
              "if an order did not go through, please try again later and we will help if it "
              f"still fails.\n\nSorry for the trouble.\n(internal ref {iid}; do not quote the "
              "suspected cause to customers until the incident is resolved)")
    if store.add_notification(iid, "draft:support", "support", body, {"segment": seg}):
        store.audit(iid, 0, "workflow", {"event": "support_draft_recorded"})
    return body


# ---------------------------------------------------------------- postmortem
def postmortem(store: Store, incident_id: str) -> str:
    """Markdown postmortem from the incident row, the brief and the audit log only."""
    inc = store.incident(incident_id)
    if inc is None:
        raise KeyError(incident_id)
    brief = inc.get("brief") or {}
    trail = store.audit_trail(incident_id)
    ev = {e["id"]: e for e in brief.get("evidence", [])}
    lines = [f"# Postmortem: {incident_id}", "",
             f"*Generated from the audit log ({len(trail)} rows) and the agent's brief. Each line "
             "cites an audit row `[a<id>]` or evidence ids. Planner: "
             f"{inc.get('planner') or 'none'}.*", "",
             "## Summary", ""]
    if brief:
        s = brief["summary"]
        lines += [f"- Severity {brief['severity']}. {s['text']} ({_cite(s['evidence'])})",
                  f"- Likely root cause (agent): **{brief['likely_root_cause']['service']}**, "
                  f"confidence {brief['confidence']}."]
        lines += [f"  - {c['text']} ({_cite(c['evidence'])})"
                  for c in brief["likely_root_cause"]["claims"]]
        est = brief["affected_customers_estimate"]
        if est.get("value") is not None:
            lines.append(f"- Affected customers (estimate): {est['value']}, {est['method']} "
                         f"({_cite(est['evidence'])})")
    else:
        lines.append("- No brief was produced.")
    lines += ["", "## Timeline (UTC)", ""]
    first = {}
    for r in trail:
        p = r["payload"] if isinstance(r["payload"], dict) else {}
        what = _timeline_text(r["kind"], p)
        if what is None:
            continue
        key = (r["kind"], p.get("event"), p.get("tool"))
        if r["kind"] in ("tool_call", "tool_result") and key in first:
            continue
        first[key] = r["id"]
        lines.append(f"- {_ts(r['ts'])}: {what} [a{r['id']}]")
    lines += ["", "## Actions", ""]
    approvals = store.approvals_for(incident_id)
    if not approvals:
        lines.append("- No reversible action was requested.")
    for a in approvals:
        lines.append(f"- {a['action']} {json.dumps(a['args'])}: **{a['status']}**"
                     + (f" by {a['decided_by']}" if a.get("decided_by") else "")
                     + f". Reason: {a['reason']}")
    lines += ["", "## Removed by the evidence verifier", ""]
    removed = brief.get("removed_claims") or []
    lines += [f"- ({r['where']}) {r['text']}: {r['reason']}" for r in removed] or ["- none"]
    lines += ["", "## Open questions", "",
              "- Was the agent's suspect the real cause? Confirm against the fault/change log; "
              "the agent's ranking is a heuristic.",
              "- Suggested actions are suggestions; none is known to prevent this failure.", "",
              "## Evidence", ""]
    lines += [f"- `{i}` ({e['kind']}): {str(e['detail'])[:200]}" for i, e in ev.items()] or [
        "- none"]
    return "\n".join(lines) + "\n"


def _cite(ids: list[str]) -> str:
    return ", ".join(f"`{i}`" for i in ids) if ids else "no evidence"


def _timeline_text(kind: str, p: dict) -> str | None:
    e = p.get("event")
    if kind == "decision" and e == "investigation_started":
        return f"agent investigation started (planner {p.get('planner')})"
    if kind == "decision" and e == "planner_fallback":
        return "LLM planner failed; deterministic planner took over"
    if kind == "decision" and e == "incident_closed":
        peak = p.get("peak_risk_ratio")
        return ("alert cleared, incident closed (risk under 0.5x the threshold for 3 windows"
                + (f"; peak {peak:.1f}x)" if isinstance(peak, int | float) else ")"))
    if kind == "decision" and e == "brief_posted":
        return f"brief posted ({p.get('tool_calls')} tool calls)"
    if kind == "tool_call":
        return f"first call to {p.get('tool')}"
    if kind == "verifier":
        return f"verifier removed {len(p.get('removed', []))} claim(s)"
    if kind == "approval_requested":
        return f"approval requested: {p.get('action')} {json.dumps(p.get('args'))}"
    if kind == "approval_decision":
        return f"approval {p.get('approval_id')} {p.get('verdict')} by {p.get('by')}"
    if kind == "approval_executed":
        return f"approved action executed: {p.get('status')}"
    if kind == "workflow" and e in ("notice_recorded", "notice_rate_limited"):
        return f"customer notice {e.split('_', 1)[1].replace('_', ' ')} ({p.get('audience')})"
    if kind == "workflow" and e in ("task_created", "task_reminded", "task_escalated",
                                    "task_done"):
        return f"{e.replace('_', ' ')}: task {p.get('task_id')} {p.get('title', '')}".strip()
    return None


def save_postmortem(store: Store, incident_id: str, out_dir: Path | None = None) -> Path:
    out_dir = out_dir or Path(os.environ.get("TG_POSTMORTEM_DIR", "data/postmortems"))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{incident_id}.md"
    path.write_text(postmortem(store, incident_id), encoding="utf-8")
    store.audit(incident_id, 0, "workflow", {"event": "postmortem_written", "path": str(path)})
    return path


# ---------------------------------------------------------------- service hook
def on_event(ev: dict, store: Store, backend) -> None:
    """Run the workflows for an alert event (registered in the agent service's hooks)."""
    iid = ev.get("incident_id")
    inc = store.incident(iid) if iid else None
    if inc is None:
        return
    if ev.get("type") == "incident_opened" and inc.get("brief"):
        brief = inc["brief"]
        writer = llm_notice_writer() if os.environ.get("TG_WORKFLOW_LLM", "0") == "1" else None
        customer_notices(brief, store, writer=writer)
        team_tasks(brief, store)
        if brief["severity"] in ("SEV1", "SEV2"):
            support_draft(brief, store)
    elif ev.get("type") == "incident_closed":
        save_postmortem(store, iid)
