"""Incident agent: tools on recorded responses, approvals, verifier, LLM planner (mocked), service.

The replay fixture (tests/fixtures/agent_replay*.json) was recorded from a real investigation
during a live fault demo (TG_AGENT_RECORD_DIR) and shrunk with traceguard.agent.replay.sanitize.
ReplayBackend raises KeyError for anything not recorded, so no test touches a real service.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from traceguard.agent import approvals
from traceguard.agent.brief import (
    BriefDraft,
    Claim,
    CustomerEstimate,
    RootCause,
    submit_brief_tool,
    verify,
)
from traceguard.agent.loop import run_incident
from traceguard.agent.planners import DeterministicPlanner, LLMPlanner, rule_base_rate
from traceguard.agent.replay import ReplayBackend
from traceguard.agent.store import Store
from traceguard.agent.tools import TOOLS, Limits, Toolbox, tool_specs

FIX = Path(__file__).parent / "fixtures"
ALERT = json.loads((FIX / "agent_replay.alert.json").read_text(encoding="utf-8"))
TOP = ALERT["suspects"][0]["service"]
READ_ONLY_VERBS = {"get", "logs"}


class ExecBackend(ReplayBackend):
    """Replay, plus a fake kubectl for approved actions (records what would have run)."""

    def kubectl(self, args, timeout=15.0):
        if args[0] in ("scale", "rollout"):
            self.kubectl_calls.append(list(args))
            return f"deployment.apps/{args[1].split('/')[-1]} changed"
        return super().kubectl(args, timeout)


@pytest.fixture
def backend():
    return ExecBackend(FIX / "agent_replay.json")


def alert(**kw):
    return {**ALERT, "incident_id": kw.pop("incident_id", "inc-test"), **kw}


def toolbox(backend, store=None, limits=None, iid="inc-test"):
    return Toolbox(backend=backend, store=store or Store(), incident_id=iid, alert=alert(),
                   limits=limits or Limits(20, 10**6, 600))


# ------------------------------------------------------------------ tools on recorded data
def test_tools_on_recorded_responses(backend):
    tb = toolbox(backend)
    calls = [("get_root_cause_ranking", {"incident_id": "inc-test"}),
             ("get_risk", {"service": TOP}),
             ("query_metrics", {"promql": f'traceguard_service_p95_ms{{service="{TOP}"}}',
                                "minutes": 15}),
             ("query_traces", {"service": TOP, "minutes": 10, "kind": "slow"}),
             ("search_logs", {"service": TOP, "minutes": 15,
                              "pattern": "error|exception|timeout|fail|refused|unavailable"}),
             ("list_recent_deploys", {"minutes": 60}),
             ("k8s_describe", {"kind": "pods", "service": TOP}),
             ("search_runbooks", {"query": f"latency downstream service {TOP}"}),
             ("get_service_owner", {"service": TOP})]
    prefixes = {"get_root_cause_ranking": "rank:", "get_risk": "risk:",
                "query_metrics": "promql:", "query_traces": "trace:", "search_logs": "log:",
                "list_recent_deploys": "deploy:", "k8s_describe": "k8s:",
                "search_runbooks": "runbook:", "get_service_owner": "owner:"}
    for name, args in calls:
        out = tb.call(name, args)
        assert "result" in out, (name, out)
        assert all(e.startswith(prefixes[name]) for e in out["evidence_ids"]), (name, out)
        assert set(out["evidence_ids"]) <= set(tb.evidence)
    assert tb.calls == len(calls)
    traces = tb.call("query_traces", {"service": TOP, "minutes": 10, "kind": "slow"})["result"]
    assert traces["traces"], "the recording has slow traces through the suspect"
    assert all(t["slowest_span"]["service"] == TOP for t in traces["traces"])
    assert not any("TraceService/Export" in t["slowest_span"]["operation"]
                   or "grpc.health" in t["slowest_span"]["operation"] for t in traces["traces"])
    assert all(c[0] in READ_ONLY_VERBS for c in backend.kubectl_calls)
    assert tb.call("query_traces", {"service": TOP, "minutes": 33})["error"].startswith("KeyError")
    assert "invalid arguments" in tb.call("query_traces", {"service": "nope"})["error"]
    assert "unknown tool" in tb.call("delete_namespace", {})["error"]


def test_tool_specs_are_strict():
    specs = tool_specs() + [submit_brief_tool()]
    assert {s["name"] for s in specs} == set(TOOLS) | {"submit_brief"}

    def walk(node):
        if isinstance(node, dict):
            assert not {"minimum", "maximum", "minLength", "maxLength", "$ref", "title"} & set(
                k for k in node if k != "properties")
            if node.get("type") == "object" and "properties" in node:
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for k, v in node.items():
                walk(v) if k != "properties" else [walk(x) for x in v.values()]
        elif isinstance(node, list):
            for x in node:
                walk(x)

    for s in specs:
        assert s["strict"] is True
        walk(s["input_schema"])


def test_limits_stop_the_investigation(backend):
    store = Store()
    brief = run_incident(alert(), store, backend, limits=Limits(3, 10**6, 600))
    trail = store.audit_trail("inc-test")
    assert sum(r["kind"] == "tool_call" for r in trail) == 3
    assert any(r["kind"] == "decision" and r["payload"].get("event") == "limit_reached"
               for r in trail)
    assert brief is not None  # a (thinner) brief is still produced


# ------------------------------------------------------------------ deterministic end to end
def test_deterministic_brief_cites_only_gathered_evidence(backend):
    store = Store()
    brief = run_incident(alert(), store, backend)
    assert brief.planner == "deterministic"
    assert brief.likely_root_cause.service == TOP
    ids = {e["id"] for e in brief.evidence}
    claims = [brief.summary, *brief.likely_root_cause.claims]
    assert all(c.evidence and set(c.evidence) <= ids for c in claims)
    assert all(set(a.evidence) <= ids for a in brief.recommended_actions)
    assert brief.removed_claims == []
    assert brief.confidence == rule_base_rate(ALERT.get("ranking_rule", "z-score"))
    assert any("deterministic" in n for n in brief.notes)
    # gated actions are only requested, never executed
    assert all(a["status"] == "pending" for a in store.approvals())
    assert all(c[0] in READ_ONLY_VERBS for c in backend.kubectl_calls)
    kinds = {r["kind"] for r in store.audit_trail("inc-test")}
    assert {"decision", "tool_call", "tool_result", "verifier"} <= kinds
    assert store.incident("inc-test")["status"] == "briefed"
    assert len(store.notifications("inc-test")) == 1


def test_duplicate_alert_is_ignored(backend):
    store = Store()
    assert run_incident(alert(), store, backend) is not None
    n_audit = len(store.audit_trail("inc-test"))
    assert run_incident(alert(), store, backend) is None
    assert len(store.audit_trail("inc-test")) == n_audit
    assert len(store.notifications("inc-test")) == 1


# ------------------------------------------------------------------ approvals
def test_approval_gating(backend):
    store = Store()
    store.open_incident("inc-a", {})
    a = approvals.request(store, "inc-a", "scale_service", {"service": TOP, "replicas": 2}, "r")
    again = approvals.request(store, "inc-a", "scale_service", {"service": TOP, "replicas": 2}, "r")
    assert again["id"] == a["id"] and len(store.approvals()) == 1  # idempotent request
    assert approvals.execute(store, a["id"], backend)["status"] == "pending"  # not approved yet
    assert backend.kubectl_calls == []
    assert store.decide(a["id"], True, "alice")
    assert not store.decide(a["id"], False, "bob")  # already decided
    first = approvals.execute(store, a["id"], backend)
    second = approvals.execute(store, a["id"], backend)  # double click / retry
    assert first["status"] == second["status"] == "succeeded"  # contract: was "executed"
    assert backend.kubectl_calls == [["scale", f"deploy/{TOP}", "--replicas=2"]]

    r = approvals.request(store, "inc-a", "rollback_deploy", {"service": TOP, "to_revision": None},
                          "r")
    store.decide(r["id"], False, "alice")
    assert approvals.execute(store, r["id"], backend)["status"] == "rejected"
    assert len(backend.kubectl_calls) == 1  # the rejected rollback never ran


@pytest.mark.parametrize("action,args", [
    ("scale_service", {"service": "frontend", "replicas": 50}),
    ("scale_service", {"service": "not-a-service", "replicas": 2}),
    ("rollback_deploy", {"service": "frontend", "to_revision": -1}),
    ("delete_deployment", {"service": "frontend"}),
])
def test_invalid_actions_are_refused(action, args):
    with pytest.raises(ValueError):
        approvals.request(Store(), "inc-x", action, args, "r")


# ------------------------------------------------------------------ verifier
def draft(**kw):
    base = dict(summary=Claim(text="s", evidence=["risk:1"]), severity="SEV2",
                likely_root_cause=RootCause(service="cartservice", claims=[
                    Claim(text="backed", evidence=["promql:q1"]),
                    Claim(text="invented", evidence=["trace:doesnotexist"]),
                    Claim(text="no evidence", evidence=[])]),
                blast_radius=["frontend"],
                affected_customers_estimate=CustomerEstimate(value=10, method="m",
                                                             evidence=["risk:1"]),
                recommended_actions=[], confidence=0.8)
    return BriefDraft(**{**base, **kw})


def test_verifier_drops_unsupported_claims():
    known = {"risk:1": {}, "promql:q1": {}}
    clean, removed = verify(draft(), known)
    assert [c.text for c in clean.likely_root_cause.claims] == ["backed"]
    assert {r["text"] for r in removed} == {"invented", "no evidence"}
    assert clean.likely_root_cause.service == "cartservice" and clean.confidence == 0.8


def test_verifier_unknown_root_cause_when_nothing_is_backed():
    clean, removed = verify(draft(), {})
    assert clean.likely_root_cause.service == "unknown"
    assert clean.confidence <= 0.2
    assert clean.affected_customers_estimate.value is None
    assert clean.summary.evidence == []
    assert len(removed) == 5


# ------------------------------------------------------------------ LLM planner (mocked client)
def block(type_, **kw):
    return SimpleNamespace(type=type_, **kw)


def response(*content, stop="tool_use"):
    return SimpleNamespace(stop_reason=stop, content=list(content),
                           usage=SimpleNamespace(input_tokens=100, output_tokens=50))


class FakeClient:
    """Returns scripted responses; records every request."""

    def __init__(self, responses):
        self.responses, self.requests = list(responses), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})  # snapshot at call time
        return self.responses.pop(0)


def brief_input(evidence_ok: str, invented: bool = True) -> dict:
    claims = [{"text": f"{TOP} latency is elevated.", "evidence": [evidence_ok]}]
    if invented:
        claims.append({"text": "A bad deploy caused this.", "evidence": ["deploy:made-up"]})
    return {"summary": {"text": "Breach predicted.", "evidence": [evidence_ok]},
            "severity": "SEV2",
            "likely_root_cause": {"service": TOP, "claims": claims},
            "blast_radius": ["frontend", TOP],
            "affected_customers_estimate": {"value": None, "method": "unknown", "evidence": []},
            "recommended_actions": [{"action": "scale_service", "service": TOP, "replicas": 2,
                                     "to_revision": None, "reason": "suggestion",
                                     "evidence": [evidence_ok]}],
            "confidence": 0.6}


def risk_id(backend):
    return f"risk:{backend.get_json('api', '/predict')['window_start']}"


def llm_run(backend, responses, store=None):
    store = store or Store()
    client = FakeClient(responses)
    brief = run_incident(alert(), store, backend,
                         planner=LLMPlanner(client=client, model="claude-opus-5-5",
                                            effort="medium"))
    return brief, client, store


def test_llm_planner_valid_brief_and_unsupported_claim_removed(backend):
    rid = risk_id(backend)
    brief, client, store = llm_run(backend, [
        response(block("text", text="Checking risk."),
                 block("tool_use", id="t1", name="get_risk", input={"service": TOP})),
        response(block("tool_use", id="t2", name="submit_brief", input=brief_input(rid))),
    ])
    assert brief.planner == "llm"
    assert [c.text for c in brief.likely_root_cause.claims] == [f"{TOP} latency is elevated."]
    assert brief.removed_claims[0]["text"] == "A bad deploy caused this."
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5" and req["output_config"] == {"effort": "medium"}
    assert req["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in req["betas"]
    assert "tool_choice" not in req  # forced tool choice is not allowed on this model
    tr = client.requests[1]["messages"][-1]["content"][0]
    assert tr["type"] == "tool_result" and tr["tool_use_id"] == "t1"
    kinds = [r["kind"] for r in store.audit_trail("inc-test")]
    assert {"prompt", "llm_response", "tool_call", "tool_result", "verifier"} <= set(kinds)
    assert [a["status"] for a in store.approvals()] == ["pending"]


def test_llm_planner_invalid_then_valid(backend):
    rid = risk_id(backend)
    bad = brief_input(rid)
    bad["severity"] = "SEV9"
    brief, client, _ = llm_run(backend, [
        response(block("tool_use", id="t0", name="get_risk", input={})),
        response(block("tool_use", id="t1", name="submit_brief", input=bad)),
        response(block("tool_use", id="t2", name="submit_brief", input=brief_input(rid))),
    ])
    assert brief.planner == "llm"
    err = client.requests[2]["messages"][-1]["content"][0]
    assert err["is_error"] is True and "Invalid brief" in err["content"]


def test_llm_planner_invalid_twice_falls_back(backend):
    bad = {"summary": "not an object"}
    brief, _, store = llm_run(backend, [
        response(block("tool_use", id="t1", name="submit_brief", input=bad)),
        response(block("tool_use", id="t2", name="submit_brief", input=bad)),
    ])
    assert brief.planner == "deterministic"
    assert any("LLM planner failed" in n for n in brief.notes)
    assert any(r["payload"].get("event") == "planner_fallback"
               for r in store.audit_trail("inc-test") if r["kind"] == "decision")


def test_llm_refusal_falls_back(backend):
    brief, client, _ = llm_run(backend, [response(stop="refusal")])
    assert brief.planner == "deterministic" and len(client.requests) == 1
    assert brief.likely_root_cause.service == TOP


def test_llm_no_brief_gets_one_nudge_then_falls_back(backend):
    done = response(block("text", text="I think it is cartservice."), stop="end_turn")
    brief, client, _ = llm_run(backend, [done, done])
    assert brief.planner == "deterministic" and len(client.requests) == 2
    assert "submit_brief" in client.requests[1]["messages"][-1]["content"]


# ------------------------------------------------------------------ service
@pytest.fixture
def svc(backend, monkeypatch, tmp_path):
    monkeypatch.setenv("TG_AGENT_CONSUME", "0")
    monkeypatch.setenv("TG_DB", str(tmp_path / "agent.db"))
    monkeypatch.setenv("TG_AGENT_LLM", "0")
    from fastapi.testclient import TestClient

    from traceguard.agent import service

    with TestClient(service.app) as client:
        service.state.backend = backend
        yield service, client


def test_service_stale_alert_ignored(svc):
    service, client = svc
    now = ALERT["window_start"] + 1000
    assert service.handle_event(alert(incident_id="inc-old"), service.state.store,
                                service.state.backend, now=now) == "ignored_stale"
    assert client.get("/incidents").json() == []


def test_service_endpoints_and_approval_flow(svc, backend):
    service, client = svc
    now = ALERT["window_start"] + 30
    st = service.state
    assert service.handle_event(alert(), st.store, st.backend, now=now) == "investigated"
    assert service.handle_event(alert(), st.store, st.backend, now=now) == "duplicate"
    assert client.get("/healthz").json() == {"status": "alive"}
    assert client.get("/readyz").json()["ready"] is True
    inc = client.get("/incidents/inc-test").json()
    assert inc["brief"]["likely_root_cause"]["service"] == TOP
    assert inc["audit"] and inc["notifications"]
    assert client.get("/incidents/nope").status_code == 404
    st.store.request_approval("inc-test", "scale_service", {"service": TOP, "replicas": 2}, "r")
    aid = client.get("/approvals", params={"status": "pending"}).json()[0]["id"]
    # a plain form POST (what a hostile web page can send without CORS) is refused
    r = client.post(f"/approvals/{aid}/approve", content="by=evil",
                    headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 422 and backend.kubectl_calls == [
        c for c in backend.kubectl_calls if c[0] in READ_ONLY_VERBS]
    pre = client.options(f"/approvals/{aid}/approve", headers={
        "origin": "https://evil.example", "access-control-request-method": "POST"})
    assert "access-control-allow-origin" not in pre.headers
    ok = client.post(f"/approvals/{aid}/approve", json={"by": "alice"}).json()
    again = client.post(f"/approvals/{aid}/approve", json={"by": "alice"}).json()
    assert ok["status"] == again["status"] == "succeeded"  # contract: was "executed"
    assert sum(c[0] == "scale" for c in backend.kubectl_calls) == 1
    assert service.handle_event({"type": "incident_closed", "incident_id": "inc-test"},
                                st.store, st.backend) == "closed"
    assert client.get("/incidents/inc-test").json()["status"] == "resolved"


def test_deterministic_planner_without_ranking_defaults_to_frontend():
    class Down:
        kubectl_calls: list = []

        def get_json(self, *a, **k):
            raise ConnectionError("down")

        def kubectl(self, *a, **k):
            raise ConnectionError("down")

        def now(self):
            return 0.0

    store = Store()
    tb = Toolbox(backend=Down(), store=store, incident_id="inc-d", alert={"incident_id": "inc-d"})
    d = DeterministicPlanner().run(tb)
    clean, _ = verify(d, tb.evidence)
    assert clean.severity == "SEV3"  # nothing observed, nothing claimed beyond the defaults
    assert "unavailable" in clean.summary.text and clean.likely_root_cause.service == "unknown"
    assert all(set(c.evidence) <= set(tb.evidence) for c in clean.likely_root_cause.claims)
