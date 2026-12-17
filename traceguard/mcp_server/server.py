"""TraceGuard as an MCP server: read-only tools any MCP client (Claude Code, Claude Desktop, an
IDE) can call.

  get_risk                 latest prediction (risk ratio, mode, frontend SLO numbers)
  get_root_cause_ranking   ranked suspects now, and at alert time for an incident
  get_incident_brief       the agent's evidence-backed brief for an incident
  list_incidents           recent incidents (ids, status, severity)
  list_open_tasks          open team tasks with owners and due times

Every tool only reads (the TraceGuard API and the agent's SQLite store). Nothing here can scale,
roll back or change any state; approvals stay in the agent service behind a human.

Run (stdio): python -m traceguard.mcp_server     env: TG_DB, TG_API_URL
"""

from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from traceguard.agent.store import Store
from traceguard.agent.tools import LiveBackend

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)


def build_server(store: Store, backend) -> MCPServer:
    server = MCPServer("traceguard", instructions=(
        "Read-only access to TraceGuard: failure-risk predictions for the Online Boutique demo, "
        "root-cause suspects, incident briefs written by the incident agent, and open tasks. "
        "Briefs cite evidence ids; suggested actions are untested suggestions."))

    def predict() -> dict:
        try:
            return backend.get_json("api", "/predict")
        except Exception as e:
            return {"error": f"TraceGuard API unavailable: {type(e).__name__}: {e}"[:300]}

    @server.tool(annotations=READ_ONLY)
    def get_risk(service: str | None = None) -> dict:
        """Latest TraceGuard prediction. risk_ratio >= 1 means alerting; mode is "model" or
        "fallback" (the SLO-proximity rule, used when the model is unavailable)."""
        p = predict()
        if "error" in p:
            return p
        keys = ("window_start", "mode", "model_version", "failure_probability", "risk_ratio",
                "alert", "incident_id", "slo_breach_now", "frontend_p99_ms",
                "frontend_error_rate", "frontend_rps", "horizon_s")
        out = {k: p.get(k) for k in keys}
        if service:
            out["service_risk"] = (p.get("service_risk") or {}).get(service)
        return out

    @server.tool(annotations=READ_ONLY)
    def get_root_cause_ranking(incident_id: str | None = None) -> dict:
        """Ranked suspect services now and, for an incident, when its alert opened. Rule
        "call-path" follows the call graph to the deepest elevated service; scores are robust
        z-scores of latency/error."""
        p = predict()
        out = {"now": p.get("suspects"), "rule": p.get("ranking_rule")} if "error" not in p \
            else {"now_error": p["error"]}
        if incident_id:
            inc = store.incident(incident_id)
            if inc is None:
                out["incident_error"] = f"unknown incident {incident_id}"
            else:
                out["at_alert"] = (inc.get("alert") or {}).get("suspects")
                out["agent_root_cause"] = ((inc.get("brief") or {}).get("likely_root_cause")
                                           or {}).get("service")
        return out

    @server.tool(annotations=READ_ONLY)
    def get_incident_brief(incident_id: str) -> dict:
        """The incident agent's brief: summary, severity, likely root cause with claims and the
        evidence ids behind each, blast radius, suggested actions (need human approval), and
        which planner wrote it (llm or deterministic)."""
        inc = store.incident(incident_id)
        if inc is None:
            return {"error": f"unknown incident {incident_id}"}
        return {"incident_id": incident_id, "status": inc["status"], "planner": inc["planner"],
                "brief": inc.get("brief")}

    @server.tool(annotations=READ_ONLY)
    def list_incidents(limit: int = 10) -> list[dict]:
        """Most recent incidents first: id, status, severity, agent's root cause."""
        out = []
        for inc in store.incidents(max(1, min(limit, 50))):
            b = inc.get("brief") or {}
            out.append({"incident_id": inc["id"], "status": inc["status"],
                        "severity": b.get("severity"),
                        "root_cause": (b.get("likely_root_cause") or {}).get("service")})
        return out

    @server.tool(annotations=READ_ONLY)
    def list_open_tasks(incident_id: str | None = None) -> list[dict]:
        """Open team tasks (owner, team, due time as a Unix timestamp), soonest due first."""
        return [{k: t[k] for k in ("id", "incident_id", "title", "team", "owner", "due_at",
                                   "reminded_at", "escalated_at")}
                for t in store.tasks(incident_id, "open")]

    return server


def main() -> None:
    store = Store(os.environ.get("TG_DB", "data/traceguard.db"))
    build_server(store, LiveBackend()).run("stdio")


if __name__ == "__main__":
    main()
