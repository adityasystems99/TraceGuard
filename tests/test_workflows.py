"""Workflows (notices, tasks, escalation, support draft, postmortem) and the MCP server."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from traceguard.agent import workflows as W
from traceguard.agent.loop import run_incident
from traceguard.agent.replay import ReplayBackend
from traceguard.agent.store import Store

FIX = Path(__file__).parent / "fixtures"
ALERT = json.loads((FIX / "agent_replay.alert.json").read_text(encoding="utf-8"))
T0 = 1_800_000_000.0


def brief(sev="SEV2", svc="productcatalogservice", iid="inc-w", actions=()):
    return {"incident_id": iid, "severity": sev,
            "summary": {"text": "Breach predicted.", "evidence": ["risk:1"]},
            "likely_root_cause": {"service": svc, "claims": [
                {"text": "p95 up", "evidence": ["promql:q1"]}]},
            "blast_radius": ["frontend", svc], "recommended_actions": list(actions),
            "affected_customers_estimate": {"value": None, "method": "-", "evidence": []},
            "confidence": 0.375, "evidence": [], "removed_claims": [], "notes": []}


def store_with(b):
    s = Store()
    s.open_incident(b["incident_id"], {})
    s.set_brief(b["incident_id"], b, "deterministic")
    return s


# ------------------------------------------------------------------ notices
def test_notices_per_segment_rate_limited_and_recorded():
    s = store_with(brief())
    out = W.customer_notices(brief(), s, now=T0)
    assert {o["audience"] for o in out} == {"shoppers browsing products", "all shoppers"}
    assert all(o["status"] == "recorded" and o["writer"] == "template" for o in out)
    body = out[0]["body"]
    assert "inc-w" in body and not any(w in body.lower() for w in W.FORBIDDEN)
    # a second incident 10 minutes later is rate-limited per segment
    b2 = brief(iid="inc-w2")
    s.open_incident("inc-w2", {})
    assert {o["status"] for o in W.customer_notices(b2, s, now=T0 + 600)} == {"rate_limited"}
    # the same incident again does not send twice (idempotency key)
    assert len([n for n in s.notifications() if n["channel"] == W.NOTICE_CHANNEL]) == 2


def test_no_notice_for_sev3():
    s = store_with(brief("SEV3"))
    assert W.customer_notices(brief("SEV3"), s, now=T0) == []
    assert s.notifications() == []


def test_llm_notice_writer_is_validated_with_retry_and_fallback():
    s = store_with(brief())
    calls: dict[str, int] = {}

    def writer(segment, impact, iid):  # first answer per segment is invalid, the retry is fine
        calls[segment] = calls.get(segment, 0) + 1
        if calls[segment] == 1:
            return f"Root cause fixed! (ref {iid})"
        return f"{segment} may see slow pages; engineers are investigating. (ref {iid})"

    out = W.customer_notices(brief(), s, now=T0, writer=writer)
    assert all(o["writer"] == "llm" and "investigating" in o["body"] for o in out)
    assert set(calls.values()) == {2}
    assert sum(r["payload"].get("event") == "notice_invalid" for r in s.audit_trail("inc-w")) == 2
    bad = W.customer_notices(brief(iid="inc-w3"), store_with(brief(iid="inc-w3")), now=T0,
                             writer=lambda *a: "We guarantee it is resolved.")
    assert all(o["writer"] == "template" for o in bad)


# ------------------------------------------------------------------ tasks
def test_tasks_due_by_severity_remind_then_escalate():
    act = [{"action": "scale_service", "service": "productcatalogservice", "replicas": 2}]
    s = store_with(brief("SEV1", actions=act))
    made = W.team_tasks(brief("SEV1", actions=act), s, now=T0)
    assert [t["team"] for t in made] == ["catalog", "catalog", "support"]
    assert all(t["due_at"] == T0 + 15 * 60 for t in made)
    assert W.team_tasks(brief("SEV1", actions=act), s, now=T0 + 5) and len(s.tasks()) == 3
    assert W.check_tasks(s, now=T0 + 60) == []                       # not yet half-way
    rem = W.check_tasks(s, now=T0 + 8 * 60)                          # past half-way
    assert {e["event"] for e in rem} == {"task_reminded"} and len(rem) == 3
    assert W.check_tasks(s, now=T0 + 9 * 60) == []                   # reminded once only
    W.complete_task(s, made[2]["id"], "sam")
    esc = W.check_tasks(s, now=T0 + 16 * 60)                         # overdue
    assert {e["event"] for e in esc} == {"task_escalated"} and len(esc) == 2
    assert W.check_tasks(s, now=T0 + 30 * 60) == []                  # escalated once only
    chans = {n["channel"] for n in s.notifications()}
    assert "#team-catalog" in chans and f"escalation:{W.ESCALATION}" in chans


def test_unknown_root_cause_goes_to_platform():
    s = store_with(brief("SEV3", svc="unknown"))
    t = W.team_tasks(brief("SEV3", svc="unknown"), s, now=T0)
    assert [x["team"] for x in t] == ["platform"] and t[0]["due_at"] == T0 + 4 * 3600


def test_support_draft_is_a_draft():
    s = store_with(brief())
    body = W.support_draft(brief(), s)
    assert "{customer_name}" in body and "inc-w" in body
    assert s.notifications()[0]["channel"] == "draft:support"


# ------------------------------------------------------------------ postmortem
def test_postmortem_from_audit_log():
    s = Store()
    replay = ReplayBackend(FIX / "agent_replay.json")
    b = run_incident({**ALERT, "incident_id": "inc-pm"}, s, replay)
    W.on_event({"type": "incident_opened", "incident_id": "inc-pm"}, s, None)
    s.close_incident("inc-pm")
    s.audit("inc-pm", 0, "decision", {"event": "incident_closed", "peak_risk_ratio": 2.5})
    md = W.postmortem(s, "inc-pm")
    assert md.startswith("# Postmortem: inc-pm")
    for c in b.likely_root_cause.claims:
        assert c.text in md and all(f"`{e}`" in md for e in c.evidence)
    timeline = md.split("## Timeline (UTC)")[1].split("## Actions")[0]
    entries = [ln for ln in timeline.splitlines() if ln.startswith("- ")]
    assert entries and all("[a" in ln for ln in entries)
    assert "incident closed" in timeline and "peak 2.5x" in timeline
    ids = {r["id"] for r in s.audit_trail("inc-pm")}
    cited = {int(x.split("]")[0]) for x in timeline.split("[a")[1:]}
    assert cited <= ids
    assert "task created" in timeline
    p = W.save_postmortem(s, "inc-pm", Path(os.environ.get("TMP", ".")) / "tg-pm-test")
    assert p.read_text(encoding="utf-8") == md


# ------------------------------------------------------------------ MCP server
class FakeAPI:
    def get_json(self, base, path, params=None, timeout=5.0):
        return {"window_start": 1, "mode": "model", "risk_ratio": 1.4, "alert": True,
                "suspects": [{"service": "productcatalogservice", "score": 2.4}],
                "ranking_rule": "call-path", "service_risk": {"cartservice": 0.3}}


def seeded_store(path=None):
    s = Store(path) if path else Store()
    b = brief()
    s.open_incident("inc-w", {"suspects": [{"service": "productcatalogservice"}]})
    s.set_brief("inc-w", b, "deterministic")
    W.team_tasks(b, s, now=T0)
    return s


def _data(res):
    if res.structured_content is not None:
        d = res.structured_content
        return d.get("result", d) if isinstance(d, dict) and set(d) == {"result"} else d
    return json.loads(res.content[0].text)


def test_mcp_session_lists_and_calls_tools():
    from mcp import Client

    from traceguard.mcp_server.server import build_server

    server = build_server(seeded_store(), FakeAPI())

    async def go():
        async with Client(server) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert set(tools) == {"get_risk", "get_root_cause_ranking", "get_incident_brief",
                                  "list_incidents", "list_open_tasks"}
            assert all(t.annotations.read_only_hint for t in tools.values())
            risk = _data(await c.call_tool("get_risk", {"service": "cartservice"}))
            rank = _data(await c.call_tool("get_root_cause_ranking", {"incident_id": "inc-w"}))
            br = _data(await c.call_tool("get_incident_brief", {"incident_id": "inc-w"}))
            tasks = _data(await c.call_tool("list_open_tasks", {}))
            missing = _data(await c.call_tool("get_incident_brief", {"incident_id": "nope"}))
            return risk, rank, br, tasks, missing

    risk, rank, br, tasks, missing = asyncio.run(go())
    assert risk["risk_ratio"] == 1.4 and risk["service_risk"] == 0.3
    assert rank["rule"] == "call-path" and rank["agent_root_cause"] == "productcatalogservice"
    assert br["brief"]["severity"] == "SEV2" and br["planner"] == "deterministic"
    assert [t["team"] for t in tasks] == ["catalog", "support"]
    assert "unknown incident" in missing["error"]


def test_mcp_over_stdio(tmp_path):
    """A real client session: launch `python -m traceguard.mcp_server` and talk over stdio."""
    from mcp import Client, StdioServerParameters

    db = tmp_path / "mcp.db"
    seeded_store(db).db.close()
    env = {**os.environ, "TG_DB": str(db), "TG_API_URL": "http://127.0.0.1:9"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "traceguard.mcp_server"],
                                   env=env, cwd=str(Path(__file__).resolve().parents[1]))

    async def go():
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            inc = _data(await c.call_tool("list_incidents", {}))
            risk = _data(await c.call_tool("get_risk", {}))
            return names, inc, risk

    names, inc, risk = asyncio.run(go())
    assert "list_open_tasks" in names
    assert inc == [{"incident_id": "inc-w", "status": "briefed", "severity": "SEV2",
                    "root_cause": "productcatalogservice"}]
    assert "TraceGuard API unavailable" in risk["error"]  # degrades, does not crash


@pytest.mark.parametrize("name", ["get_risk", "list_open_tasks"])
def test_mcp_tools_have_descriptions(name):
    from traceguard.mcp_server.server import build_server

    server = build_server(Store(), FakeAPI())

    async def go():
        from mcp import Client

        async with Client(server) as c:
            return {t.name: t for t in (await c.list_tools()).tools}[name]

    assert len(asyncio.run(go()).description) > 30
