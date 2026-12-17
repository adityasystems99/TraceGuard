"""Two planners that investigate an incident and draft a brief.

DeterministicPlanner: a fixed, explainable sequence of tool calls (ranking -> risk -> metrics ->
  traces -> logs -> deploys -> pods -> runbook -> owner) and rules that turn the results into
  claims. It needs no LLM, so it is what runs when no API key is configured, and it is the
  safe fallback when the LLM planner fails.
LLMPlanner: Claude (Anthropic Messages API, model from LLM_MODEL) chooses tool calls in a manual
  loop and submits the brief through a strict `submit_brief` tool. Its output is validated with
  Pydantic; one invalid answer gets the validation errors back for one retry, a second one
  raises PlannerFailed so the caller falls back to the deterministic planner.
Both only see evidence returned by tools in this incident, and both go through the same
verifier afterwards.
"""

from __future__ import annotations

import calendar
import json
import os
import time
from pathlib import Path

from pydantic import ValidationError

from traceguard.agent.brief import (
    Action,
    BriefDraft,
    Claim,
    CustomerEstimate,
    RootCause,
    submit_brief_tool,
)
from traceguard.agent.tools import LimitExceeded, Toolbox, tool_specs


class PlannerFailed(RuntimeError):
    pass


RULES_FILE = Path(__file__).resolve().parents[2] / "results" / "full" / "rootcause_rules.json"


def rule_base_rate(rule: str) -> float | None:
    """How often this ranking rule's top suspect was the injected fault's target on dev-period
    (train+val) incidents, from scripts/eval_rootcause_rules.py. None if not measured."""
    try:
        d = json.loads(RULES_FILE.read_text(encoding="utf-8"))
        return float(d["rules"][rule]["dev (train+val)"]["top1"])
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _ok(out: dict) -> dict | None:
    return out.get("result") if "result" in out else None


class DeterministicPlanner:
    name = "deterministic"

    def run(self, tb: Toolbox) -> BriefDraft:
        r: dict[str, dict | None] = {}

        def call(key, tool, args):
            try:
                r[key] = _ok(tb.call(tool, args))
            except LimitExceeded as e:
                r[key] = None
                tb.audit("decision", {"event": "limit_reached", "detail": str(e)})

        call("rank", "get_root_cause_ranking", {"incident_id": tb.incident_id})
        rule = (r["rank"] or {}).get("rule", "z-score")
        suspects = (r["rank"] or {}).get("at_alert") or []
        top = suspects[0] if suspects else {"service": "frontend", "score": 0.0,
                                            "signal": "srv_p95"}
        svc = top["service"]
        call("risk", "get_risk", {"service": svc})
        call("svc_p95", "query_metrics",
             {"promql": f'traceguard_service_p95_ms{{service="{svc}"}}', "minutes": 15})
        call("caller_p95", "query_metrics",
             {"promql": f'traceguard_service_caller_p95_ms{{service="{svc}"}}', "minutes": 15})
        call("fe_p99", "query_metrics", {"promql": "traceguard_frontend_p99_ms", "minutes": 15})
        call("traces", "query_traces", {"service": svc, "minutes": 10, "kind": "slow"})
        call("logs", "search_logs", {"service": svc,
                                     "pattern": "error|exception|timeout|fail|refused|unavailable",
                                     "minutes": 15})
        call("deploys", "list_recent_deploys", {"minutes": 60})
        call("pods", "k8s_describe", {"kind": "pods", "service": svc})
        symptom = "error rate" if "err" in top.get("signal", "") else "latency"
        call("runbook", "search_runbooks", {"query": f"{symptom} downstream service {svc}"})
        call("owner", "get_service_owner", {"service": svc})
        return self.draft(tb, svc, top, suspects, r, symptom, rule)

    @staticmethod
    def draft(tb, svc, top, suspects, r, symptom, rule="z-score") -> BriefDraft:
        risk = r.get("risk") or {}
        risk_id = f"risk:{risk['window_start']}" if risk.get("window_start") else None
        rank_id = f"rank:{tb.incident_id}"
        claims: list[Claim] = []
        if suspects and svc != "frontend":
            others = ", ".join(f"{s['service']} z {s['score']}" for s in suspects[1:])
            claims.append(Claim(text=f"When the alert opened, the {rule} ranking put {svc} first "
                                     f"(its own robust z {top['score']} on {top['signal']}"
                                     + (f"; next: {others}" if others else "") + ").",
                                evidence=[rank_id]))
        elif suspects:
            claims.append(Claim(text="No downstream service was clearly abnormal when the alert "
                                     f"opened (highest robust z {max(s['score'] for s in suspects)}"
                                     "); the frontend itself is the default suspect.",
                                evidence=[rank_id]))
        q = r.get("svc_p95") or {}
        series = q.get("series") or []
        for key, view in (("svc_p95", "inside the service"),
                          ("caller_p95", "as seen by its callers, network included")):
            qq = r.get(key) or {}
            ss = qq.get("series") or []
            if ss and ss[0].get("max") is not None:
                claims.append(Claim(text=f"{svc} p95 latency {view}: peak {_ms(ss[0]['max'])}, "
                                         f"min {_ms(ss[0]['min'])}, last {_ms(ss[0]['last'])} "
                                         "over the last 15 min.",
                                    evidence=[_promql_id(tb, qq)]))
        tr = (r.get("traces") or {}).get("traces") or []
        if tr:
            t = tr[0]
            ss = t["slowest_span"]
            claims.append(Claim(text=f"In the slowest sampled trace through {svc} "
                                     f"({t['duration_ms']} ms end to end), {svc}'s slowest span "
                                     f"was {ss['operation']} ({ss['ms']} ms).",
                                evidence=[f"trace:{t['trace_id']}"]))
        lg = r.get("logs") or {}
        if lg.get("lines"):
            claims.append(Claim(text=f"{lg['matches']} recent {svc} log lines match error "
                                     f"patterns, e.g. \"{lg['lines'][-1]['line'][:160]}\".",
                                evidence=[lg["lines"][-1]["id"]]))
        pods = (r.get("pods") or {}).get("pods") or []
        last = max((p.get("last_restart_at") or "" for p in pods), default="")
        if last and _age_s(last, tb.backend.now()) <= 3600:  # older restarts are not this incident
            claims.append(Claim(text=f"A {svc} pod restarted recently (last restart finished at "
                                     f"{last}; {sum(p['restarts'] for p in pods)} restarts in "
                                     "the pods' lifetime).", evidence=[f"k8s:pods/{svc}"]))
        deploys = (r.get("deploys") or {}).get("deploys") or []
        svc_deploys = [d for d in deploys if d["replicaset"].startswith(svc + "-")]
        if svc_deploys:
            d = svc_deploys[-1]
            claims.append(Claim(text=f"{svc} was deployed recently ({d['replicaset']} at "
                                     f"{d['created']}), a possible contributor.",
                                evidence=[f"deploy:{d['replicaset']}"]))

        ratio = risk.get("risk_ratio") or 0.0
        breaching = bool(risk.get("slo_breach_now"))
        severity = "SEV1" if breaching else ("SEV2" if ratio >= 1 else "SEV3")
        if not risk:
            head = "Current risk is unavailable (the TraceGuard API did not answer)"
        elif ratio >= 1:
            head = (f"TraceGuard predicts a frontend SLO breach within the next minute (risk "
                    f"{ratio:.1f}x the alert threshold, scorer mode {risk.get('mode')})")
        else:
            head = (f"Risk is now below the alert threshold ({ratio:.2f}x, scorer mode "
                    f"{risk.get('mode')}); the alert may be clearing")
        summary = Claim(
            text=head + f"; top suspect {svc}." + (" The SLO is breached right now."
                                                   if breaching else ""),
            evidence=[i for i in (risk_id, rank_id) if i])
        blast = sorted({s["service"] for s in suspects if s["score"] >= 3} | {"frontend", svc})
        rps = risk.get("frontend_rps")
        est = CustomerEstimate(
            value=int(round(rps * 60)) if rps else None,
            method="frontend requests per minute at alert time (a proxy for affected sessions; "
                   "there is no customer database in this demo)",
            evidence=[risk_id] if (rps and risk_id) else [])

        actions: list[Action] = []
        rb = (r.get("runbook") or {}).get("runbooks") or []
        if rb:
            actions.append(Action(action="investigate", service=svc,
                                  reason=f"Follow runbook '{rb[0]['title']}'.",
                                  evidence=[rb[0]["id"]]))
        if svc_deploys:
            actions.append(Action(action="rollback_deploy", service=svc, to_revision=None,
                                  reason="Recent deploy coincides with the incident; rolling "
                                         "back is reversible. Needs human approval.",
                                  evidence=[f"deploy:{svc_deploys[-1]['replicaset']}"]))
        elif svc != "frontend" and symptom == "latency" and claims:
            actions.append(Action(action="scale_service", service=svc, replicas=2,
                                  reason=f"{svc} latency is the top anomaly; a second replica "
                                         "may absorb load if it is saturated (untested as a "
                                         "fix). Needs human approval.",
                                  evidence=[rank_id] + ([_promql_id(tb, q)] if series else [])))
        base = rule_base_rate(rule)
        conf = base if base is not None else 0.2
        return BriefDraft(summary=summary, severity=severity,
                          likely_root_cause=RootCause(service=svc, claims=claims),
                          blast_radius=blast, affected_customers_estimate=est,
                          recommended_actions=actions, confidence=conf)


def _ms(v: float | None) -> str:
    if v is None:
        return "n/a"
    return f"{v:.2f} ms" if v < 10 else f"{v:.0f} ms"


def _age_s(iso: str, now: float) -> float:
    try:
        return now - calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return float("inf")


def _promql_id(tb: Toolbox, q: dict) -> str:
    for eid, e in tb.evidence.items():
        if eid.startswith("promql:") and json.loads(e["detail"]).get("promql") == q.get("promql"):
            return eid
    return "promql:?"


SYSTEM = """You are TraceGuard's incident investigator for the Online Boutique microservices \
demo running on Kubernetes. An alert predicts that the user-facing frontend will breach its \
SLO (p99 latency, error rate or traffic) within about a minute.

Investigate with the read-only tools, then call submit_brief once.
- Every claim, every recommended action and the customer estimate must cite evidence ids \
returned by tool results in this conversation. Anything without valid evidence is deleted \
before anyone sees it, so do not state what you have not observed.
- If the evidence does not identify a root cause, set the service to "unknown" and keep \
confidence low.
- The frontend's latency rises whenever any downstream service is slow; prefer the deepest \
abnormal service on the call path.
- Recommended actions are suggestions for a human. scale_service and rollback_deploy only run \
after a person approves them; do not claim they will fix the problem.
- Keep the investigation short: a handful of targeted tool calls."""


class LLMPlanner:
    name = "llm"

    def __init__(self, client=None, model: str | None = None, effort: str | None = None):
        self.model = model or os.environ.get("LLM_MODEL", "claude-opus-5-5")
        self.effort = effort or os.environ.get("LLM_EFFORT", "medium")
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic(timeout=60.0, max_retries=2)
        return self._client

    def run(self, tb: Toolbox) -> BriefDraft:
        tools = tool_specs() + [submit_brief_tool()]
        alert = {k: tb.alert.get(k) for k in ("incident_id", "window_start", "risk_ratio",
                                              "mode", "suspects", "top_signals")}
        messages: list[dict] = [{"role": "user", "content":
                                 f"New alert:\n{json.dumps(alert, indent=1)}\n\nInvestigate "
                                 f"(budget: {tb.limits.max_tool_calls} tool calls) and submit "
                                 f"the brief with submit_brief."}]
        retries = 1
        while True:
            tb.check_limits()
            tb.audit("prompt", {"model": self.model, "message": messages[-1]})
            resp = self.client.beta.messages.create(
                model=self.model, max_tokens=16000, system=SYSTEM, tools=tools,
                messages=messages, output_config={"effort": self.effort},
                betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            tb.tokens += resp.usage.input_tokens + resp.usage.output_tokens
            tb.audit("llm_response", {"stop_reason": resp.stop_reason,
                                      "content": [_block(b) for b in resp.content],
                                      "usage": {"input": resp.usage.input_tokens,
                                                "output": resp.usage.output_tokens}})
            if resp.stop_reason in ("refusal", "max_tokens"):
                raise PlannerFailed(f"LLM stopped with {resp.stop_reason}")
            messages.append({"role": "assistant", "content": resp.content})
            uses = [b for b in resp.content if b.type == "tool_use"]
            if not uses:
                if retries:
                    retries -= 1
                    messages.append({"role": "user", "content":
                                     "Please call submit_brief now with the evidence you have."})
                    continue
                raise PlannerFailed("LLM finished without submitting a brief")
            results, brief = [], None
            for u in uses:
                if u.name == "submit_brief":
                    try:
                        brief = BriefDraft.model_validate(u.input)
                        results.append({"type": "tool_result", "tool_use_id": u.id,
                                        "content": "accepted"})
                    except ValidationError as e:
                        if not retries:
                            raise PlannerFailed(f"invalid brief twice: {e.error_count()} "
                                                "errors") from e
                        retries -= 1
                        results.append({"type": "tool_result", "tool_use_id": u.id,
                                        "is_error": True, "content": "Invalid brief: " +
                                        json.dumps(e.errors(include_url=False), default=str)})
                else:
                    out = tb.call(u.name, u.input)
                    results.append({"type": "tool_result", "tool_use_id": u.id,
                                    "content": json.dumps(out, default=str)[:20000],
                                    **({"is_error": True} if "error" in out else {})})
            if brief is not None:
                return brief
            messages.append({"role": "user", "content": results})


def _block(b) -> dict:
    if hasattr(b, "model_dump"):
        return b.model_dump()
    return {k: getattr(b, k) for k in ("type", "text", "name", "input", "id") if hasattr(b, k)}


def make_planner():
    """LLM planner only when explicitly enabled (TG_AGENT_LLM=1); otherwise deterministic."""
    if os.environ.get("TG_AGENT_LLM", "0") == "1":
        return LLMPlanner()
    return DeterministicPlanner()
