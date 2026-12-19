import { useEffect, useState, type ReactNode } from "react";
import type { EvalFile, Incident, LivePrediction, MetaFile } from "../types";
import { CRITICAL, DARK, GOOD, WARNING } from "../theme";
import { fmtProb } from "../format";
import {
  STATUS_LABEL, breachReasons, breachText, fmtAgo, fmtClock, fmtMs, fmtPct, riskRatio, riskStatus,
  STATUS_ICON, fmtRatio, ruleBaseRate, signalLabel, type AlertEvent, type IconKind, type SloLimits,
} from "../controlRoom";

// ---------- small shared pieces

/** Status glyph: shape carries the meaning together with the label, never colour alone. */
export function StatusIcon({ kind }: { kind: IconKind }) {
  const c = { good: GOOD, warning: WARNING, critical: CRITICAL, live: GOOD, off: CRITICAL, clock: WARNING, recorded: DARK.ink2 }[kind];
  return (
    <svg className={`cr-icon ${kind}`} viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
      {kind === "good" && <><circle cx="8" cy="8" r="7" fill={c} /><path d="M4.5 8.2l2.3 2.3 4.7-4.9" stroke="#0b0e10" strokeWidth="1.8" fill="none" /></>}
      {kind === "warning" && <><path d="M8 1.5l7 12.5H1z" fill={c} /><path d="M8 6v3.6M8 11.3v.9" stroke="#0b0e10" strokeWidth="1.7" /></>}
      {kind === "critical" && <><path d="M5.1 1h5.8L15 5.1v5.8L10.9 15H5.1L1 10.9V5.1z" fill={c} /><path d="M5.5 5.5l5 5m0-5l-5 5" stroke="#fff" strokeWidth="1.7" /></>}
      {kind === "live" && <circle cx="8" cy="8" r="4.5" fill={c} className="cr-pulse" />}
      {kind === "off" && <><circle cx="8" cy="8" r="6.2" fill="none" stroke={c} strokeWidth="1.8" /><path d="M3.8 12.2l8.4-8.4" stroke={c} strokeWidth="1.8" /></>}
      {kind === "clock" && <><circle cx="8" cy="8" r="6.2" fill="none" stroke={c} strokeWidth="1.8" /><path d="M8 4.5V8l2.4 1.6" stroke={c} strokeWidth="1.8" fill="none" /></>}
      {kind === "recorded" && <><circle cx="8" cy="8" r="6.2" fill="none" stroke={c} strokeWidth="1.8" /><circle cx="8" cy="8" r="2.6" fill={c} /></>}
    </svg>
  );
}

/** "12 s ago", refreshed every second without re-rendering the rest of the page. */
export function Ago({ since }: { since: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  return <>{fmtAgo(Math.max(0, (now - since) / 1000))}</>;
}

/** Tiny line of recent values with an optional dashed limit (no axes: the tile shows the number). */
export function Sparkline({ values, limit, label }: { values: (number | null)[]; limit?: number | null; label: string }) {
  const pts = values.map((v, i) => [i, v] as const).filter((p): p is readonly [number, number] => p[1] != null && Number.isFinite(p[1]));
  if (pts.length < 2) return null;
  const W = 120;
  const H = 30;
  const max = Math.max(...pts.map((p) => p[1]), limit ?? 0) * 1.08 || 1;
  const x = (i: number) => (i / Math.max(1, values.length - 1)) * W;
  const y = (v: number) => H - (v / max) * (H - 2) - 1;
  return (
    <svg className="cr-spark" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={label}>
      {limit != null && limit <= max && <line x1="0" x2={W} y1={y(limit)} y2={y(limit)} stroke={DARK.ink2} strokeWidth="1" strokeDasharray="3 3" vectorEffect="non-scaling-stroke" />}
      <polyline points={pts.map(([i, v]) => `${x(i)},${y(v)}`).join(" ")} fill="none" stroke={DARK.series} strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

// ---------- current risk

export function RiskSummary({ p, when, evaluation, slo }: {
  p: LivePrediction; when: ReactNode; evaluation: EvalFile | null; slo: SloLimits | null;
}) {
  const status = riskStatus(p);
  const ratio = riskRatio(p);
  const fallback = p.mode === "fallback" || p.failure_probability == null;
  const thr = fallback ? `${p.threshold.toFixed(2)} (rule score)` : fmtProb(p.threshold);
  // gauge: 0.01x .. 100x the threshold on a log scale, threshold in the middle
  const gauge = ratio != null && ratio > 0 ? Math.max(0, Math.min(100, 50 + 25 * Math.log10(ratio))) : null;
  const signals = p.top_signals ?? [];
  const suspects = p.suspects ?? [];
  const rate = ruleBaseRate(evaluation, p.ranking_rule);
  const reasons = breachReasons(p, slo);
  const ttf = p.estimated_seconds_to_failure;

  return (
    <>
      <div className={`cr-status ${status}`}>
        <StatusIcon kind={STATUS_ICON[status]} />
        <span>{STATUS_LABEL[status]}</span>
        <small>{when}</small>
      </div>
      <div className="cr-hero-row">
        <div>
          <div className="cr-hero-num">{fallback ? fmtRatio(ratio) : fmtProb(p.failure_probability)}</div>
          <div className="cr-hero-label">
            {fallback ? "fallback rule score ÷ its threshold (model not loaded)" : `probability of an SLO breach in the next ${p.horizon_s} s`}
          </div>
        </div>
        <dl className="cr-facts">
          <div><dt>alert threshold</dt><dd>{thr}</dd></div>
          <div><dt>risk vs threshold</dt><dd>{fmtRatio(ratio)}</dd></div>
          <div><dt>est. time to failure</dt>
            <dd>{ttf != null ? `≈ ${Math.round(ttf)} s` : "N/A"}</dd></div>
        </dl>
      </div>
      {gauge != null && (
        <div className="cr-gauge" role="img" aria-label={`risk is ${fmtRatio(ratio)} the alert threshold`}>
          <div className="cr-gauge-track"><i className={status} style={{ width: `${gauge}%` }} /><b style={{ left: "50%" }} /></div>
          <div className="cr-gauge-scale"><span>0.01×</span><span>threshold</span><span>100×</span></div>
        </div>
      )}
      <p className="cr-ttf-note">
        {ttf != null
          ? "Time to failure is the model's own estimate; it is only made while an alert is active."
          : fallback ? "The fallback rule gives no time-to-failure estimate." : "No time-to-failure estimate: the API makes one only while an alert is active."}
      </p>
      <h4 className="cr-h4">Why this status</h4>
      <ul className="cr-why">
        <li>
          {fallback
            ? `The model is not loaded; the fallback SLO-proximity rule is at ${fmtRatio(ratio)} its threshold.`
            : p.alert
              ? `The model's breach probability (${fmtProb(p.failure_probability)}) is ${fmtRatio(ratio)} its alert threshold (${fmtProb(p.threshold)}).`
              : `Predicted risk (${fmtProb(p.failure_probability)}) is below the alert threshold (${fmtProb(p.threshold)}).`}
        </li>
        {p.slo_breach_now && (
          <li>
            {reasons.length ? `SLO breached in this window: ${reasons.join("; ")}.` : "The API reports the frontend SLO as breached in this window."}
            {!p.alert && " The predicted risk is below the threshold in this window."}
          </li>
        )}
        {signals.length > 0 && (
          <li>Most abnormal signals: {signals.map((s, i) => (
            <span key={s.service + s.signal}>{i > 0 && "; "}<strong>{s.service}</strong>, {signalLabel(s.signal)} (robust z {s.z.toFixed(1)})</span>
          ))}.</li>
        )}
        {(p.alert || p.slo_breach_now) && suspects.length > 0 && (
          <li>
            Suspects ranked by the {p.ranking_rule ?? "z-score"} rule: {suspects.map((s) => s.service).join(", ")}.{" "}
            {rate != null
              ? `On dev incidents this rule named the injected service first ${fmtPct(rate, 0)} of the time, so treat it as a lead, not a cause.`
              : "A ranking of abnormal services, not a confirmed cause."}
          </li>
        )}
      </ul>
    </>
  );
}

// ---------- frontend indicators

export function Indicators({ history, index, slo }: { history: LivePrediction[]; index: number; slo: SloLimits | null }) {
  const p = history[index] as LivePrediction | undefined;
  const recent = history.slice(Math.max(0, index - 29), index + 1);
  const tile = (key: string, label: string, value: string, limitText: string, bad: boolean | null, spark: ReactNode) => (
    <div className="cr-tile" key={key}>
      <div className="cr-tile-head">
        <span>{label}</span>
        {bad != null && <span className={`cr-flag ${bad ? "bad" : "ok"}`}><StatusIcon kind={bad ? "critical" : "good"} />{bad ? "over limit" : "within limit"}</span>}
      </div>
      <div className="cr-tile-value">{value}</div>
      <div className="cr-tile-sub">{limitText}</div>
      {spark}
    </div>
  );
  const na = "N/A";
  return (
    <div className="cr-indicators">
      {tile("p99", "Frontend p99 latency", p ? fmtMs(p.frontend_p99_ms) : na,
        slo ? `SLO limit ${fmtMs(slo.p99_ms)}` : "SLO limit N/A", p && slo ? p.frontend_p99_ms > slo.p99_ms : null,
        <Sparkline values={recent.map((x) => x.frontend_p99_ms)} limit={slo?.p99_ms} label="frontend p99 latency, recent windows" />)}
      {tile("err", "Frontend error rate", p ? fmtPct(p.frontend_error_rate, 2) : na,
        slo ? `SLO limit ${fmtPct(slo.error_rate, 0)}` : "SLO limit N/A", p && slo ? p.frontend_error_rate > slo.error_rate : null,
        <Sparkline values={recent.map((x) => x.frontend_error_rate)} limit={slo?.error_rate} label="frontend error rate, recent windows" />)}
      {tile("rps", "Frontend traffic", p ? `${p.frontend_rps.toFixed(1)} req/s` : na,
        slo ? `SLO floor ${slo.min_rps.toFixed(1)} req/s` : "SLO floor N/A", p && slo ? p.frontend_rps < slo.min_rps : null,
        <Sparkline values={recent.map((x) => x.frontend_rps)} limit={slo?.min_rps} label="frontend requests per second, recent windows" />)}
      <div className="cr-tile">
        <div className="cr-tile-head"><span>Frontend SLO</span></div>
        <div className={`cr-tile-value cr-slo ${p ? (p.slo_breach_now ? "bad" : "ok") : ""}`}>
          {p ? <><StatusIcon kind={p.slo_breach_now ? "critical" : "good"} />{p.slo_breach_now ? "Breached" : "Within SLO"}</> : na}
        </div>
        <div className="cr-tile-sub">
          {p ? `${recent.filter((x) => x.slo_breach_now).length} of the last ${recent.length} windows breached` : "no scored window yet"}
        </div>
        <div className="cr-tile-sub">{slo ? "limits from the recorded dataset's SLO config" : ""}</div>
      </div>
    </div>
  );
}

// ---------- services

const riskColor = (z: number) => (z >= 6 ? CRITICAL : z >= 3 ? WARNING : DARK.series);

export function ServicePanel({ history, index, meta, injectedTarget, selected, onSelect }: {
  history: LivePrediction[]; index: number; meta: MetaFile | null; injectedTarget: string | null;
  selected: string | null; onSelect: (s: string | null) => void;
}) {
  const [all, setAll] = useState(false);
  const p = history[index] as LivePrediction | undefined;
  if (!p) return <p className="muted">No scored window yet, so there is no per-service risk to show.</p>;
  const ranked = Object.entries(p.service_risk).sort((a, b) => b[1] - a[1]);
  const shown = all ? ranked : ranked.slice(0, 5);
  const maxZ = Math.max(8, ...ranked.map((r) => r[1]));
  const ranking = p.alert || p.slo_breach_now; // suspects are only meaningful during an alert or breach
  const suspectRank = (s: string) => (ranking ? (p.suspects ?? []).findIndex((x) => x.service === s) : -1);
  return (
    <>
      <ul className="cr-services">
        {shown.map(([s, z]) => {
          const rank = suspectRank(s);
          return (
            <li key={s}>
              <button type="button" className={s === selected ? "sel" : ""} aria-expanded={s === selected}
                onClick={() => onSelect(s === selected ? null : s)}>
                <span className="cr-svc-name">{s}{rank >= 0 && <span className="cr-badge">suspect #{rank + 1}</span>}</span>
                <span className="cr-meter"><i style={{ width: `${(Math.max(0, z) / maxZ) * 100}%`, background: riskColor(z) }} /></span>
                <span className="cr-svc-z">{z.toFixed(1)}</span>
              </button>
              {s === selected && <ServiceDetail s={s} history={history} index={index} meta={meta} injected={s === injectedTarget} />}
            </li>
          );
        })}
      </ul>
      {ranked.length > 5 && (
        <button type="button" className="cr-link" onClick={() => setAll(!all)}>{all ? "Show top 5" : `Show all ${ranked.length} services`}</button>
      )}
    </>
  );
}

function ServiceDetail({ s, history, index, meta, injected }: {
  s: string; history: LivePrediction[]; index: number; meta: MetaFile | null; injected: boolean;
}) {
  const p = history[index];
  const signals = (p.top_signals ?? []).filter((x) => x.service === s);
  const suspect = (p.suspects ?? []).find((x) => x.service === s);
  const calls = meta?.call_graph.filter((e) => e.from === s).map((e) => e.to) ?? null;
  const callers = meta?.call_graph.filter((e) => e.to === s).map((e) => e.from) ?? null;
  const recent = history.slice(Math.max(0, index - 29), index + 1);
  return (
    <div className="cr-svc-detail">
      <dl className="cr-facts">
        <div><dt>risk (robust z)</dt><dd>{p.service_risk[s]?.toFixed(2) ?? "N/A"}</dd></div>
        <div><dt>p95 latency</dt><dd>{fmtMs(p.service_p95_ms[s])}</dd></div>
        <div><dt>p95 seen by callers</dt><dd>{fmtMs(p.service_caller_p95_ms?.[s])}</dd></div>
      </dl>
      <Sparkline values={recent.map((x) => x.service_risk[s] ?? null)} limit={3} label={`${s} risk, recent windows`} />
      <p className="note">Risk = how abnormal this service's latency or error rate is versus normal training traffic (0 normal, 3 or more clearly abnormal). Dashed line = 3.</p>
      <ul className="cr-why">
        {suspect && (p.alert || p.slo_breach_now) && <li>Suspect #{(p.suspects ?? []).indexOf(suspect) + 1} by the {p.ranking_rule ?? "z-score"} rule (signal: {signalLabel(suspect.signal)}, z {suspect.score.toFixed(2)}).</li>}
        {signals.map((x) => <li key={x.signal}>Among the most abnormal signals: {signalLabel(x.signal)} (z {x.z.toFixed(1)}).</li>)}
        <li>Calls: {calls ? (calls.length ? calls.join(", ") : "none") : "N/A"}. Called by: {callers ? (callers.length ? callers.join(", ") : "none (entry point)") : "N/A"}.</li>
        {injected && <li><strong>Ground truth:</strong> the fault log says this run's fault was injected into {s}.</li>}
      </ul>
    </div>
  );
}

// ---------- alerts and incidents

export function AlertPanel({ events, selected, onSelect, onShow, briefs, onOpenIncident, live, injected }: {
  events: AlertEvent[]; selected: string | null; onSelect: (k: string | null) => void; onShow: (e: AlertEvent) => void;
  briefs: Map<string, Incident>; onOpenIncident: (id: string) => void; live: boolean;
  injected: { fault: string; target: string } | null;
}) {
  if (!events.length) return null;
  const list = [...events].reverse(); // newest first
  return (
    <ul className="cr-alerts">
      {list.map((e) => {
        const b = breachText(e.breach);
        const sus = e.atStart.suspects?.[0]?.service ?? null;
        const isSel = e.key === selected;
        return (
          <li key={e.key} className={isSel ? "sel" : ""}>
            <button type="button" aria-expanded={isSel} onClick={() => onSelect(isSel ? null : e.key)}>
              <span className="cr-alert-time">{fmtClock(e.start)}</span>
              <span className={`cr-chip ${e.open ? "open" : "closed"}`}><StatusIcon kind={e.open ? "warning" : "recorded"} />{e.open ? "Open" : "Closed"}</span>
              <span className="cr-alert-svc">{sus ?? "service N/A"}</span>
              <span className={`cr-alert-rel ${b.tone}`}>{b.text}</span>
            </button>
            {isSel && (
              <AlertDetail e={e} brief={e.incidentId ? briefs.get(e.incidentId) ?? null : null} live={live}
                injected={injected} onShow={() => onShow(e)} onOpenIncident={onOpenIncident} />
            )}
          </li>
        );
      })}
    </ul>
  );
}

function AlertDetail({ e, brief, live, injected, onShow, onOpenIncident }: {
  e: AlertEvent; brief: Incident | null; live: boolean; injected: { fault: string; target: string } | null;
  onShow: () => void; onOpenIncident: (id: string) => void;
}) {
  const p = e.atStart;
  const b = breachText(e.breach);
  const dur = e.until - e.start;
  return (
    <div className="cr-alert-detail">
      <p>
        <strong>{e.incidentId ?? "Alert without an incident id"}</strong>: {fmtClock(e.start)} to {e.open ? "now (still open)" : `${fmtClock(e.until)} (${dur} s)`}.
        Peak risk {e.peakRatio != null ? `${fmtRatio(e.peakRatio)} the alert threshold` : "N/A"}.
      </p>
      <p className={b.tone}>{b.text}.{b.sub && <span className="cr-sub"> {b.sub}</span>}</p>
      <h4 className="cr-h4">Evidence when it opened</h4>
      <ul className="cr-why">
        {(p.top_signals ?? []).map((s) => <li key={s.service + s.signal}>{s.service}: {signalLabel(s.signal)}, robust z {s.z.toFixed(1)}</li>)}
        {(p.suspects ?? []).length > 0 && <li>Suspects ({p.ranking_rule ?? "z-score"} rule): {(p.suspects ?? []).map((s) => s.service).join(", ")}</li>}
        {!p.top_signals && !(p.suspects ?? []).length && <li>No signal breakdown in this window.</li>}
        {injected && <li>Ground truth (fault log): {injected.fault} injected into {injected.target}.</li>}
      </ul>
      {p.mitigation && (
        <p className="cr-advice">
          <span className="cr-advice-tag">Advisory</span> {p.mitigation.service}: {p.mitigation.symptom}. {p.mitigation.suggestion}{" "}
          <span className="cr-sub">A heuristic suggestion for a person. Nothing is executed automatically, and it has not been tested to prevent failures.</span>
        </p>
      )}
      {brief?.brief && (
        <p>
          Agent brief ({brief.brief.planner === "llm" ? "LLM planner" : "deterministic planner, no LLM"}): {brief.brief.summary.text}{" "}
          Named root cause: <strong>{brief.brief.likely_root_cause.service}</strong>.
        </p>
      )}
      <div className="cr-actions">
        <button type="button" onClick={onShow}>Show on timeline</button>
        {e.incidentId && (brief || live) && (
          <button type="button" onClick={() => onOpenIncident(e.incidentId!)}>
            {live ? "Open in Incidents (live agent)" : "Open the incident brief"}
          </button>
        )}
        {e.incidentId && !brief && !live && <span className="muted">No agent brief was recorded for this incident.</span>}
      </div>
    </div>
  );
}
