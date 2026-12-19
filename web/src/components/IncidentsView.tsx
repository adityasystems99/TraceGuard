import { useEffect, useRef, useState } from "react";
import type { Incident, IncidentFocus, IncidentsFile, Principal } from "../types";
import { AGENT_OVERRIDE_KEY, agentBase, getConfig, isLocalDemo, loginHref, normalizeBase, saveOverride } from "../config";
import { HttpError, describeError, getJson, isAuthError, request } from "../http";
import { Card, Markdown } from "./common";

const fmtT = (t?: number | null) => (t ? new Date(t * 1000).toLocaleTimeString() : "–");

const POLL_MS = 10000;
const MAX_BACKOFF_MS = 60000;
/** Approving runs kubectl on the server before it answers. */
const ACTION_TIMEOUT_MS = 60000;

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

/** What GET /me on the agent said about this user. */
type MeState =
  | { kind: "loading" }
  | { kind: "ok"; me: Principal }
  | { kind: "legacy" } // older agent without /me (and without authentication)
  | { kind: "signin" }
  | { kind: "forbidden" }
  | { kind: "error"; message: string };

/** Roles are hierarchical: admin includes operator. */
function hasOperator(roles: readonly string[]): boolean {
  return roles.includes("operator") || roles.includes("admin");
}

/** Whether Approve/Reject/Done are offered, and if not, why (shown next to the buttons). */
function permission(me: MeState): { allowed: boolean; reason: string | null } {
  switch (me.kind) {
    case "ok":
      return hasOperator(me.me.roles)
        ? { allowed: true, reason: null }
        : { allowed: false, reason: `Your role (${me.me.roles.join(", ") || "none"}) can view incidents but not decide approvals or close tasks: that needs the operator role.` };
    case "legacy":
      return { allowed: true, reason: null };
    case "loading":
      return { allowed: false, reason: "Checking your role…" };
    case "signin":
      return { allowed: false, reason: "Sign in to decide approvals." };
    case "forbidden":
      return { allowed: false, reason: "Your account is not allowed to use the agent." };
    case "error":
      return { allowed: false, reason: `Could not check your role (${me.message}), so decisions are disabled.` };
  }
}

interface Ops {
  agent: string;
  allowed: boolean;
  reason: string | null;
  onChange: () => void;
}

function IncidentDetail({ inc, ops }: { inc: Incident; ops?: Ops }) {
  const b = inc.brief;
  const agent = ops?.agent;
  const [pm, setPm] = useState<string | null>(inc.postmortem ?? null);
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    setPm(inc.postmortem ?? null);
    if (agent && inc.status === "resolved")
      request(`${agent}/incidents/${encodeURIComponent(inc.id)}/postmortem`)
        .then((r) => r.text()).then(setPm).catch(() => setPm(null));
  }, [inc.id, inc.status, inc.postmortem, agent]);

  /**
   * One POST, never retried automatically: approving runs an action on the cluster. The body
   * carries no identity; the server takes it from the signed-in user.
   */
  const act = async (key: string, path: string, label: string, confirmText?: string) => {
    if (!ops || busy) return;
    if (confirmText && !window.confirm(confirmText)) return;
    setBusy(key);
    setMsg(null);
    try {
      const row = await getJson<{ status?: string }>(`${ops.agent}${path}`, { method: "POST", json: {}, timeoutMs: ACTION_TIMEOUT_MS });
      setMsg({ ok: true, text: `${label}: status is now “${row.status ?? "updated"}”.` });
    } catch (e) {
      const timedOut = e instanceof HttpError && e.kind === "timeout";
      setMsg({ ok: false, text: `${label} failed: ${describeError(e)}.${timedOut ? " The server may still be working on it: check the status after the refresh before trying again." : ""}` });
    } finally {
      setBusy(null);
      ops.onChange();
    }
  };
  const decide = (a: Incident["approvals"][number], verdict: "approve" | "reject") =>
    act(`a${a.id}`, `/approvals/${a.id}/${verdict}`, `${verdict === "approve" ? "Approve" : "Reject"} #${a.id}`,
      verdict === "approve" ? `Approve #${a.id}: ${a.action} ${JSON.stringify(a.args)}?\n\nThe agent runs this action on the cluster once.` : undefined);
  const done = (t: Incident["tasks"][number]) => act(`t${t.id}`, `/tasks/${t.id}/done`, `Task #${t.id} done`);

  const decisionButtons = (a: Incident["approvals"][number]) => {
    if (!ops || a.status !== "pending") return null;
    const dis = !ops.allowed || busy !== null;
    const title = ops.reason ?? undefined;
    return (
      <>
        <button className="act" disabled={dis} title={title} onClick={() => decide(a, "approve")}>{busy === `a${a.id}` ? "Working…" : "Approve"}</button>{" "}
        <button className="act" disabled={dis} title={title} onClick={() => decide(a, "reject")}>Reject</button>
      </>
    );
  };

  if (!b) return <Card title={inc.id}><p className="muted">Investigating… (status {inc.status})</p></Card>;
  const ev = Object.fromEntries(b.evidence.map((e) => [e.id, e]));
  const anyPending = inc.approvals.some((a) => a.status === "pending");
  const anyOpenTask = inc.tasks.some((t) => t.status !== "done");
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
              <td>{decisionButtons(a)}</td></tr>
          ))}</tbody></table>
        {ops && !ops.allowed && ops.reason && (anyPending || anyOpenTask) && <p className="note">{ops.reason}</p>}
        {msg && <p className={`decision-msg ${msg.ok ? "ok" : "miss"}`} role="status">{msg.text}</p>}
      </Card>
      <div className="grid2">
        <Card title="Team tasks" note="Due time from severity; reminder at half-way, escalation once overdue.">
          <div className="table-wrap"><table><thead><tr><th>task</th><th>team</th><th>due</th><th>reminded</th><th>escalated</th><th>status</th>{ops && <th></th>}</tr></thead>
            <tbody>{inc.tasks.map((t) => (
              <tr key={t.id}><td className="wrap">{t.title}</td><td>{t.team}</td><td>{fmtT(t.due_at)}</td><td>{fmtT(t.reminded_at)}</td><td>{fmtT(t.escalated_at)}</td><td>{t.status}</td>
                {ops && <td>{t.status !== "done" && (
                  <button className="act" disabled={!ops.allowed || busy !== null} title={ops.reason ?? undefined} onClick={() => done(t)}>
                    {busy === `t${t.id}` ? "Working…" : "Mark done"}
                  </button>
                )}</td>}
              </tr>
            ))}</tbody></table></div>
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

/** GET /me on the agent. 404 = an older agent without authentication (it still decides itself). */
async function loadMe(agent: string): Promise<MeState> {
  try {
    const r = await request(`${agent}/me`, { allow: [404] });
    if (r.status === 404) return { kind: "legacy" };
    const me = (await r.json()) as Principal;
    if (!me || !Array.isArray(me.roles)) return { kind: "error", message: "unexpected /me answer" };
    return { kind: "ok", me };
  } catch (e) {
    if (e instanceof HttpError && e.kind === "signin") return { kind: "signin" };
    if (e instanceof HttpError && e.kind === "forbidden") return { kind: "forbidden" };
    return { kind: "error", message: describeError(e) };
  }
}

/** GET /incidents, then each incident's detail. A failed detail drops that incident, not the list. */
async function loadIncidents(agent: string): Promise<{ list: Incident[]; partial: number }> {
  const list = await getJson<unknown>(`${agent}/incidents`);
  if (!Array.isArray(list)) throw new Error("GET /incidents did not answer a list");
  const results = await Promise.allSettled(
    (list as Incident[]).map((i) => getJson<Incident>(`${agent}/incidents/${encodeURIComponent(i.id)}`)));
  const auth = results.find((r) => r.status === "rejected" && isAuthError(r.reason));
  if (auth && auth.status === "rejected") throw auth.reason;
  const full = results.flatMap((r) => (r.status === "fulfilled" ? [r.value] : []));
  return { list: full, partial: results.length - full.length };
}

/**
 * Poll the agent every 10 s, one request chain at a time (the next load starts after the last
 * finished). Errors back off up to 60 s; 401/403 stop polling until `retry()`.
 */
function useAgent(agent: string, active: boolean) {
  const [live, setLive] = useState<Incident[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [blocked, setBlocked] = useState<"signin" | "forbidden" | null>(null);
  const [me, setMe] = useState<MeState>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);
  const reloadRef = useRef<() => void>(() => {});

  useEffect(() => {
    if (!active || !agent) return;
    let stop = false;
    let timer: number | undefined;
    let failures = 0;
    setMe({ kind: "loading" });
    loadMe(agent).then((m) => { if (!stop) setMe(m); });
    const load = async () => {
      window.clearTimeout(timer);
      try {
        const { list, partial } = await loadIncidents(agent);
        if (stop) return;
        failures = 0;
        setLive(list);
        setBlocked(null);
        setErr(partial ? `${partial} incident(s) could not be loaded and are not shown.` : null);
      } catch (e) {
        if (stop) return;
        if (isAuthError(e)) {
          setBlocked(e.kind === "signin" ? "signin" : "forbidden");
          setErr(null);
          return; // no timer: wait for the user
        }
        failures += 1;
        setErr(`agent not reachable at ${agent}: ${describeError(e)}`);
      }
      if (stop) return;
      const delay = failures ? Math.min(MAX_BACKOFF_MS, POLL_MS * 2 ** (failures - 1)) * (0.8 + Math.random() * 0.4) : POLL_MS;
      timer = window.setTimeout(load, delay);
    };
    reloadRef.current = () => { void load(); };
    void load();
    return () => {
      stop = true;
      window.clearTimeout(timer);
      reloadRef.current = () => {};
    };
  }, [agent, active, attempt]);

  return { live, err, blocked, me, reload: () => reloadRef.current(), retry: () => setAttempt((a) => a + 1) };
}

export function IncidentsView({ recorded, recordedLoading = false, focus }: {
  recorded: IncidentsFile | null; recordedLoading?: boolean; focus?: IncidentFocus | null;
}) {
  const [agent, setAgent] = useState(agentBase);
  const [draft, setDraft] = useState(agent);
  const canEdit = getConfig().allowEndpointOverride;
  // with no recorded incidents bundled (e.g. a production image), open the live agent
  const [mode, setMode] = useState<"recorded" | "live">(
    focus?.mode ?? (recorded || recordedLoading || !agent ? "recorded" : "live"));
  const { live, err, blocked, me, reload, retry } = useAgent(agent, mode === "live");
  const [sel, setSel] = useState(0);
  const list = mode === "live" ? live ?? [] : recorded?.incidents ?? [];
  const ids = list.map((i) => i.id).join("|");
  // the control room asked for one incident: select it once it is in the list
  useEffect(() => {
    if (!focus) return;
    const k = ids.split("|").indexOf(focus.id);
    if (k >= 0) setSel(k);
  }, [focus, ids]);
  const inc = list[Math.min(sel, list.length - 1)];
  const perm = permission(me);
  const login = loginHref();

  const connect = () => {
    const typed = normalizeBase(draft);
    saveOverride(AGENT_OVERRIDE_KEY, typed);
    const url = typed || getConfig().agentBaseUrl;
    setDraft(url);
    if (url === agent) retry();
    setAgent(url);
  };

  const liveNote = isLocalDemo()
    ? <>Live mode: talks to the agent service (<code>make agent</code>, port 8001). Approve runs the action on the cluster, once, after you confirm.</>
    : <>Live mode: incidents from the TraceGuard agent. Approve runs the action on the cluster, once; only operators can decide.</>;
  return (
    <>
      <Card note={mode === "recorded"
        ? "Recorded mode: incidents the agent investigated during live `make demo` runs (results/live/*_incident.json)."
        : liveNote}>
        <div className="controls">
          <button className={mode === "recorded" ? "tab active" : "tab"} onClick={() => setMode("recorded")}>Recorded</button>
          <button className={mode === "live" ? "tab active" : "tab"} onClick={() => setMode("live")}>Live agent</button>
          {mode === "live" && canEdit && (
            <form className="cr-url" onSubmit={(e) => { e.preventDefault(); connect(); }}>
              <input className="url" value={draft} placeholder="http://localhost:8001" spellCheck={false} aria-label="Agent URL"
                onChange={(e) => setDraft(e.target.value)} />
              <button className="act" type="submit">{agent && normalizeBase(draft) === agent ? "Reload" : "Connect"}</button>
            </form>
          )}
          {mode === "live" && !canEdit && <span className="endpoint">Agent <code>{agent || "not configured"}</code></span>}
          <select value={sel} onChange={(e) => setSel(Number(e.target.value))} aria-label="Incident">
            {list.map((i, k) => <option key={i.id} value={k}>{i.id} · {i.brief?.severity ?? i.status} · {i.brief?.likely_root_cause.service ?? ""}</option>)}
          </select>
        </div>
        {mode === "live" && agent && !(err && me.kind === "error") && <WhoAmI me={me} />}
        {mode === "live" && !agent && <p className="muted">No agent is configured for this deployment (agentBaseUrl in config.json).</p>}
        {mode === "live" && blocked === "signin" && (
          <p className="miss">Sign-in required to read incidents.{" "}
            {login ? <a href={login}>Sign in</a> : "This dashboard has no auth proxy configured; ask the operator."}{" "}
            <button className="act" onClick={retry}>Retry</button></p>
        )}
        {mode === "live" && blocked === "forbidden" && (
          <p className="miss">Your role does not allow reading incidents (HTTP 403). <button className="act" onClick={retry}>Retry</button></p>
        )}
        {err && mode === "live" && <p className="miss">{err}</p>}
        {mode === "recorded" && !recorded && (recordedLoading
          ? <p className="muted">Loading recorded incidents…</p>
          : <p className="muted">No recorded incidents are bundled with this site. Use the live agent.</p>)}
        {!list.length && (mode === "live" ? live !== null : !!recorded) && <p className="muted">No incidents yet.</p>}
        {focus && list.length > 0 && !list.some((i) => i.id === focus.id) && (
          <p className="muted">Incident {focus.id} is not in this list{mode === "live" ? " (the agent service may not have investigated it)" : ""}.</p>
        )}
      </Card>
      {inc && <IncidentDetail key={`${mode}|${inc.id}`} inc={inc}
        ops={mode === "live" ? { agent, allowed: perm.allowed, reason: perm.reason, onChange: reload } : undefined} />}
    </>
  );
}

function WhoAmI({ me }: { me: MeState }) {
  switch (me.kind) {
    case "loading": return <p className="whoami">Checking who you are…</p>;
    case "ok":
      return me.me.auth === "none"
        ? <p className="whoami">Authentication is disabled on this agent (development): you act as “{me.me.name}” with role {me.me.roles.join(", ")}.</p>
        : <p className="whoami">Signed in as <strong>{me.me.name || me.me.subject}</strong> · role {me.me.roles.join(", ") || "none"}{hasOperator(me.me.roles) ? "" : " (view only)"}</p>;
    case "legacy": return <p className="whoami">This agent has no /me endpoint (an older version without authentication): decisions are recorded without a user name.</p>;
    case "signin": return null; // the sign-in message above covers it
    case "forbidden": return <p className="whoami">Your account is not allowed to use the agent.</p>;
    case "error": return <p className="whoami">Could not check your role: {me.message}</p>;
  }
}
