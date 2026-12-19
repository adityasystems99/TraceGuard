import { useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { API_OVERRIDE_KEY, apiBase, getConfig, isLocalDemo, loginHref, normalizeBase, saveOverride } from "../config";
import { useLiveFeed, type LiveFeed } from "../liveFeed";
import { CRITICAL, SERIES, TEXT2, fmtTime } from "../theme";
import { Card, StatTile } from "./common";
import { fmtProb } from "../format";

function statusText(feed: LiveFeed, api: string): string {
  switch (feed.phase) {
    case "idle": return "not connected";
    case "connecting": return "connecting…";
    case "signin": return "sign-in required (HTTP 401)";
    case "forbidden": return "your role does not allow this (HTTP 403)";
    case "disconnected": return `cannot reach ${api}: ${feed.error}`;
    case "warming": return `connected: ${feed.warming}`;
    default: return `connected: model ${String(feed.health?.model)}, kafka ${feed.health?.kafka_connected ? "ok" : "down"}`;
  }
}

export function LiveView() {
  const [api, setApi] = useState(apiBase());
  const [draft, setDraft] = useState(api);
  const feed = useLiveFeed(api);
  const { latest, history } = feed;
  const canEdit = getConfig().allowEndpointOverride;
  const login = loginHref();

  const connect = () => {
    const typed = normalizeBase(draft);
    saveOverride(API_OVERRIDE_KEY, typed);
    const url = typed || getConfig().apiBaseUrl;
    setDraft(url);
    if (url === api) feed.retry();
    setApi(url);
  };

  const risks = latest ? Object.entries(latest.service_risk).sort((a, b) => b[1] - a[1]) : [];

  return (
    <>
      <Card title="Live mode: connect to a running TraceGuard API"
        note={isLocalDemo()
          ? <>Run <code>make up</code> locally; the API listens on <code>http://localhost:8000</code>. To use this page from Vercel, expose the API with a tunnel (e.g. <code>cloudflared tunnel --url http://localhost:8000</code>) and paste the https URL, or deploy with a <code>config.json</code>.</>
          : <>This deployment reads live predictions from <code>{api || "(no API configured)"}</code>.</>}>
        <div className="controls">
          {canEdit && <>
            <input className="url" value={draft} placeholder="http://localhost:8000" onChange={(e) => setDraft(e.target.value)} />
            <button className="tab active" onClick={connect}>Connect</button>
          </>}
          <span className="pill">{statusText(feed, api)}</span>
          {(feed.phase === "signin" || feed.phase === "forbidden") && <button className="act" onClick={feed.retry}>Retry</button>}
          {feed.phase === "signin" && login && <a href={login}>Sign in</a>}
        </div>
      </Card>
      {latest && (
        <>
          <div className="tiles">
            <StatTile label={latest.mode === "fallback" ? "FALLBACK rule: SLO proximity (no model)" : `failure probability (next ${latest.horizon_s} s)`} value={latest.mode === "fallback" ? `${(latest.risk_ratio ?? 0).toFixed(2)}× threshold` : fmtProb(latest.failure_probability)} sub={`alert threshold ${latest.mode === "fallback" ? latest.threshold.toFixed(2) : fmtProb(latest.threshold)} · ${(latest.risk_ratio ?? (latest.failure_probability ?? 0) / latest.threshold).toFixed(1)}× threshold${latest.incident_id ? ` · incident ${latest.incident_id}` : ""}`} />
            <StatTile label="TraceGuard alert" value={latest.alert ? "ALERT" : "OK"} sub={latest.estimated_seconds_to_failure != null ? `est. ~${latest.estimated_seconds_to_failure.toFixed(0)} s to failure` : undefined} />
            <StatTile label="frontend SLO now" value={latest.slo_breach_now ? "BREACHED" : "within SLO"} sub={`p99 ${latest.frontend_p99_ms.toFixed(0)} ms · ${latest.frontend_rps.toFixed(1)} req/s`} />
            <StatTile label="inference time" value={`${(latest.inference_seconds * 1000).toFixed(1)} ms`} sub={`window ${fmtTime(latest.window_start)}`} />
          </div>
          <Card title="Failure probability (live, log scale)" note="The raw probabilities are small; what matters is crossing the dashed alert threshold, which was chosen by cross-validation.">
            <ResponsiveContainer width="100%" height={220}>
              <LineChart data={history.map((h) => ({ t: h.window_start, p: h.failure_probability == null ? null : Math.max(1e-4, h.failure_probability), breach: h.slo_breach_now ? 1 : null }))}>
                <CartesianGrid stroke="#eee" vertical={false} />
                <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtTime} stroke={TEXT2} fontSize={11} minTickGap={40} />
                <YAxis scale="log" domain={[1e-4, 1]} allowDataOverflow tickFormatter={(v: number) => fmtProb(v)} stroke={TEXT2} fontSize={11} width={56} />
                <Tooltip labelFormatter={(t) => fmtTime(Number(t))} />
                <ReferenceLine y={latest.threshold} stroke={CRITICAL} strokeDasharray="6 4" />
                <Line dataKey="p" name="failure probability" stroke={SERIES[0]} dot={false} strokeWidth={2} isAnimationActive={false} />
                <Line dataKey="breach" name="SLO breached (at 100%)" stroke={CRITICAL} dot={false} strokeWidth={3} type="stepAfter" isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </Card>
          <div className="grid2">
            <Card title="Per-service risk (live)">
              <ul className="risk-list">
                {risks.map(([s, v]) => (
                  <li key={s}>
                    <span>{s}</span>
                    <span className="bar"><i style={{ width: `${Math.min(100, (v / 8) * 100)}%`, background: v >= 6 ? CRITICAL : v >= 3 ? "#fbb315" : SERIES[0] }} /></span>
                    <span>{v.toFixed(1)}</span>
                  </li>
                ))}
              </ul>
            </Card>
            <Card title="Suggested mitigation" note="Suggestion only: a heuristic pointer for a human. It is not executed automatically and has not been tested to prevent failures.">
              {latest.alert ? (
                <p><strong>{latest.mitigation.service}</strong>: {latest.mitigation.symptom}.<br />{latest.mitigation.suggestion}</p>
              ) : (
                <p className="muted">No alert: nothing to suggest.</p>
              )}
            </Card>
          </div>
        </>
      )}
    </>
  );
}
