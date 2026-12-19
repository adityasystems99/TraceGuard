import { useEffect, useState } from "react";
import type { Incident, IncidentFocus, IncidentsFile } from "../types";
import { Card, Markdown } from "./common";

const fmtT = (t?: number | null) => (t ? new Date(t * 1000).toLocaleTimeString() : "–");

function Evidence({ ids, ev }: { ids: string[]; ev: Record<string, { kind: string; detail: string }> }) {
  if (!ids.length) return <span className="miss">no evidence</span>;
  return (
    <>
      {ids.map((i) => (
        <code key={i} className="ev" title={ev[i]?.detail ?? "not in this incident's evidence"}>{i}</code>
      ))}
    </>
  );
}

function IncidentDetail({ inc, agent, onChange }: { inc: Incident; agent?: string; onChange?: () => void }) {
  const b = inc.brief;
  const [pm, setPm] = useState<string | null>(inc.postmortem ?? null);
  useEffect(() => {
    setPm(inc.postmortem ?? null);
    if (agent && inc.status === "resolved")
      fetch(`${agent}/incidents/${inc.id}/postmortem`).then((r) => (r.ok ? r.text() : null)).then(setPm).catch(() => setPm(null));
  }, [inc.id, inc.status, inc.postmortem, agent]);
  const decide = async (id: number, verdict: "approve" | "reject") => {
    await fetch(`${agent}/approvals/${id}/${verdict}`, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ by: "web-ui" }),
    });
    onChange?.();
  };
  if (!b) return <Card title={inc.id}><p className="muted">Investigating… (status {inc.status})</p></Card>;
  const ev = Object.fromEntries(b.evidence.map((e) => [e.id, e]));
  return (
    <>
      <Card title={`${inc.id} · ${b.severity} · ${inc.status}`}
        note={<>Written by the <strong>{b.planner === "llm" ? "LLM planner (Claude)" : "deterministic planner (rules, no LLM)"}</strong>. Every claim lists the evidence ids a tool returned in this incident (hover an id for the raw evidence); claims without valid evidence are removed. Confidence: {b.confidence.toFixed(3)}.</>}>
        <p className="lead">{b.summary.text} <Evidence ids={b.summary.evidence} ev={ev} /></p>
        <h4>Likely root cause: {b.likely_root_cause.service}</h4>
        {inc.injected && (
          <p>Injected fault (from the demo's fault log): {inc.injected.fault} on {inc.injected.target}:{" "}
            {inc.injected.target === b.likely_root_cause.service
              ? <span className="ok">the agent named the injected service</span>
              : <span className="miss">the agent named a different service (a miss)</span>}</p>
        )}
        <ul>{b.likely_root_cause.claims.map((c, i) => <li key={i}>{c.text} <Evidence ids={c.evidence} ev={ev} /></li>)}</ul>
        <p className="muted">Blast radius: {b.blast_radius.join(", ")}. Affected customers (estimate): {b.affected_customers_estimate.value ?? "unknown"}, {b.affected_customers_estimate.method}.</p>
        {b.notes.map((n, i) => <p key={i} className="note">{n}</p>)}
        {b.removed_claims.length > 0 && (
          <><h4>Removed by the evidence verifier</h4>
            <ul>{b.removed_claims.map((r, i) => <li key={i}>({r.where}) {r.text}: <span className="miss">{r.reason}</span></li>)}</ul></>
        )}
      </Card>
      <Card title="Suggested actions and approvals" note="Suggestions only: none is known to fix this failure. Scale and rollback run only after a person approves, and exactly once.">
        <ul>{b.recommended_actions.map((a, i) => <li key={i}><strong>{a.action}</strong> {a.service}{a.replicas ? ` → ${a.replicas} replicas` : ""}: {a.reason} <Evidence ids={a.evidence} ev={ev} /></li>)}</ul>
        <table><thead><tr><th>approval</th><th>action</th><th>status</th><th>decided by</th><th></th></tr></thead>
          <tbody>{inc.approvals.map((a) => (
            <tr key={a.id}><td>#{a.id}</td><td>{a.action} {JSON.stringify(a.args)}</td><td>{a.status}</td><td>{a.decided_by ?? "–"}</td>
              <td>{agent && a.status === "pending" ? <><button onClick={() => decide(a.id, "approve")}>Approve</button> <button onClick={() => decide(a.id, "reject")}>Reject</button></> : null}</td></tr>
          ))}</tbody></table>
      </Card>
      <div className="grid2">
        <Card title="Team tasks" note="Due time from severity; reminder at half-way, escalation once overdue.">
          <div className="table-wrap"><table><thead><tr><th>task</th><th>team</th><th>due</th><th>reminded</th><th>escalated</th><th>status</th></tr></thead>
            <tbody>{inc.tasks.map((t) => <tr key={t.id}><td className="wrap">{t.title}</td><td>{t.team}</td><td>{fmtT(t.due_at)}</td><td>{fmtT(t.reminded_at)}</td><td>{fmtT(t.escalated_at)}</td><td>{t.status}</td></tr>)}</tbody></table></div>
        </Card>
        <Card title="Notices, reminders and drafts" note="Recorded only: there is no email, SMS or Slack delivery in this demo.">
          <ul className="notices">{inc.notifications.map((n) => <li key={n.id}><span className="pill">{n.channel}</span> <em>{n.audience}</em><br />{n.body}</li>)}</ul>
        </Card>
      </div>
      {pm && <Card title="Postmortem (generated from the audit log)"><Markdown text={pm} /></Card>}
      <Card title={`Audit log (${inc.audit.length} steps)`}>
        <div className="table-wrap"><table><thead><tr><th>#</th><th>time</th><th>kind</th><th>payload</th></tr></thead>
          <tbody>{inc.audit.map((r) => <tr key={r.id}><td>{r.id}</td><td>{fmtT(r.ts)}</td><td>{r.kind}</td><td className="wrap">{JSON.stringify(r.payload).slice(0, 220)}</td></tr>)}</tbody></table></div>
      </Card>
    </>
  );
}

export function IncidentsView({ recorded, focus }: { recorded: IncidentsFile | null; focus?: IncidentFocus | null }) {
  const [mode, setMode] = useState<"recorded" | "live">(focus?.mode ?? "recorded");
  const [agent, setAgent] = useState(() => localStorage.getItem("tg_agent_url") || "http://localhost:8001");
  const [live, setLive] = useState<Incident[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState(0);
  const load = async () => {
    try {
      const list: Incident[] = await (await fetch(`${agent}/incidents`)).json();
      const full = await Promise.all(list.map(async (i) => (await fetch(`${agent}/incidents/${i.id}`)).json()));
      setLive(full); setErr(null);
    } catch (e) { setErr(`agent not reachable at ${agent}: ${e}`); }
  };
  useEffect(() => {
    if (mode !== "live") return;
    localStorage.setItem("tg_agent_url", agent);
    load();
    const id = setInterval(load, 10000);
    return () => clearInterval(id);
  }, [mode, agent]); // eslint-disable-line react-hooks/exhaustive-deps
  const list = mode === "live" ? live ?? [] : recorded?.incidents ?? [];
  const ids = list.map((i) => i.id).join("|");
  // the control room asked for one incident: select it once it is in the list
  useEffect(() => {
    if (!focus) return;
    const k = ids.split("|").indexOf(focus.id);
    if (k >= 0) setSel(k);
  }, [focus, ids]);
  const inc = list[Math.min(sel, list.length - 1)];
  return (
    <>
      <Card note={mode === "recorded"
        ? "Recorded mode: incidents the agent investigated during live `make demo` runs (results/live/*_incident.json)."
        : "Live mode: talks to the agent service on your machine (`make agent`, port 8001). Approve/Reject here really runs kubectl."}>
        <div className="controls">
          <button className={mode === "recorded" ? "tab active" : "tab"} onClick={() => setMode("recorded")}>Recorded</button>
          <button className={mode === "live" ? "tab active" : "tab"} onClick={() => setMode("live")}>Live agent</button>
          {mode === "live" && <input className="url" value={agent} onChange={(e) => setAgent(e.target.value)} />}
          <select value={sel} onChange={(e) => setSel(Number(e.target.value))}>
            {list.map((i, k) => <option key={i.id} value={k}>{i.id} · {i.brief?.severity ?? i.status} · {i.brief?.likely_root_cause.service ?? ""}</option>)}
          </select>
        </div>
        {err && mode === "live" && <p className="miss">{err}</p>}
        {!list.length && <p className="muted">No incidents yet.</p>}
        {focus && list.length > 0 && !list.some((i) => i.id === focus.id) && (
          <p className="muted">Incident {focus.id} is not in this list{mode === "live" ? " (the agent service may not have investigated it)" : ""}.</p>
        )}
      </Card>
      {inc && <IncidentDetail inc={inc} agent={mode === "live" ? agent : undefined} onChange={load} />}
    </>
  );
}
