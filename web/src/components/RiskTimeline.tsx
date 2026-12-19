import {
  CartesianGrid, ComposedChart, Line, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { TooltipContentProps } from "recharts";
import type { LivePrediction } from "../types";
import { CRITICAL, DARK, fmtTime } from "../theme";
import { fmtProb } from "../format";
import { STATUS_LABEL, fmtClock, fmtRatio, riskRatio, riskStatus, type AlertEvent } from "../controlRoom";

// Plot area offset: chart margin + y-axis width (the event lanes below line up with it).
const M = { top: 10, right: 16, left: 8, bottom: 0 };
const Y_AXIS_W = 64;

interface Row { t: number; v: number | null; thr: number; i: number }

function runs(h: LivePrediction[]): [number, number][] {
  const out: [number, number][] = [];
  let s = -1;
  h.forEach((p, i) => {
    if (p.slo_breach_now && s < 0) s = i;
    if ((!p.slo_breach_now || i === h.length - 1) && s >= 0) {
      out.push([s, p.slo_breach_now ? i : i - 1]);
      s = -1;
    }
  });
  return out;
}

export interface FaultSpan { label: string; start: number; end: number }

export function RiskTimeline({ history, events, windowS, selectedIndex, selectedEvent, fault, onSelectIndex, onSelectEvent }: {
  history: LivePrediction[];
  events: AlertEvent[];
  windowS: number;
  selectedIndex: number;
  selectedEvent: string | null;
  fault: FaultSpan | null;
  onSelectIndex: (i: number) => void;
  onSelectEvent: (key: string) => void;
}) {
  if (history.length < 2) {
    return <p className="muted cr-empty">The timeline appears after two scored windows (one window every {windowS} s).</p>;
  }
  // probability with its threshold when the model scored every window; otherwise the ratio to the threshold
  const useProb = history.every((p) => p.failure_probability != null);
  const rows: Row[] = history.map((p, i) => {
    const v = useProb ? p.failure_probability : riskRatio(p);
    return { t: p.window_start, v: v != null && v > 0 ? v : null, thr: useProb ? p.threshold : 1, i };
  });
  const vals = rows.flatMap((r) => (r.v != null ? [r.v, r.thr] : [r.thr]));
  const lo = 10 ** Math.floor(Math.log10(Math.min(...vals)));
  const hi = useProb ? 1 : 10 ** Math.ceil(Math.log10(Math.max(...vals) * 1.01));
  const t0 = history[0].window_start;
  const t1 = history[history.length - 1].window_start + windowS;
  const pct = (t: number) => `${Math.max(0, Math.min(100, ((t - t0) / (t1 - t0)) * 100))}%`;
  const width = (a: number, b: number) => `${Math.max(0.6, ((Math.min(b, t1) - Math.max(a, t0)) / (t1 - t0)) * 100)}%`;
  const sel = history[selectedIndex];
  const fmtV = (v: number) => (useProb ? fmtProb(v) : fmtRatio(v));
  const fmtX = t1 - t0 < 600 ? fmtClock : fmtTime; // seconds on the axis for short sessions
  const ticks = [];
  for (let e = Math.log10(lo); e <= Math.log10(hi) + 1e-9; e++) ticks.push(10 ** e);

  const Tip = ({ active, payload }: TooltipContentProps) => {
    const row = payload?.[0]?.payload as Row | undefined;
    if (!active || !row) return null;
    const p = history[row.i];
    return (
      <div className="cr-tip">
        <strong>{fmtClock(p.window_start)}</strong>
        <div>{useProb ? "failure probability" : "risk / threshold"}: {row.v != null ? fmtV(row.v) : "N/A"}</div>
        <div>alert threshold: {fmtV(row.thr)}</div>
        <div>status: {STATUS_LABEL[riskStatus(p)]}{p.incident_id ? ` · ${p.incident_id}` : ""}</div>
        {p.suspects?.[0] && <div>top suspect: {p.suspects[0].service}</div>}
        <div className="cr-tip-hint">click to inspect this window</div>
      </div>
    );
  };

  return (
    <div className="cr-timeline">
      <ResponsiveContainer width="100%" height={240}>
        <ComposedChart data={rows} margin={M} style={{ cursor: "pointer" }}
          onClick={(s) => { if (typeof s?.activeTooltipIndex === "number") onSelectIndex(s.activeTooltipIndex); }}>
          <CartesianGrid stroke={DARK.grid} vertical={false} />
          <XAxis dataKey="t" type="number" domain={[t0, t1]} tickFormatter={fmtX} stroke={DARK.axis}
            tick={{ fill: DARK.ink2, fontSize: 11 }} minTickGap={48} />
          <YAxis scale="log" domain={[lo, hi]} ticks={ticks} allowDataOverflow width={Y_AXIS_W} stroke={DARK.axis}
            tick={{ fill: DARK.ink2, fontSize: 11 }} tickFormatter={(v: number) => fmtV(v)} />
          {runs(history).map(([a, b]) => (
            <ReferenceArea key={a} x1={history[a].window_start} x2={history[b].window_start + windowS}
              y1={lo} y2={hi} fill={CRITICAL} fillOpacity={0.2} ifOverflow="hidden" />
          ))}
          {sel && <ReferenceLine x={sel.window_start} stroke={DARK.ink} strokeWidth={1} strokeDasharray="2 3" />}
          <Tooltip content={Tip} cursor={{ stroke: DARK.ink2, strokeWidth: 1 }} isAnimationActive={false} />
          <Line dataKey="thr" name="alert threshold" stroke={DARK.ink2} strokeDasharray="6 4" strokeWidth={1.5}
            dot={false} activeDot={false} isAnimationActive={false} type="stepAfter" />
          <Line dataKey="v" name={useProb ? "failure probability" : "risk / threshold"} stroke={DARK.series}
            strokeWidth={2} dot={false} activeDot={{ r: 4, stroke: DARK.surface, strokeWidth: 2 }}
            isAnimationActive={false} connectNulls={false} />
        </ComposedChart>
      </ResponsiveContainer>
      <div className="cr-lanes" style={{ gridTemplateColumns: `${M.left + Y_AXIS_W}px 1fr ${M.right}px` }}>
        <span className="cr-lane-label">alerts</span>
        <div className="cr-lane-track">
          {events.map((e) => (
            <button key={e.key} type="button"
              className={`cr-lane-seg alert${e.key === selectedEvent ? " sel" : ""}${e.open ? " open" : ""}`}
              style={{ left: pct(e.start), width: width(e.start, e.until) }}
              aria-label={`${e.incidentId ?? "alert"} from ${fmtClock(e.start)}${e.open ? ", still open" : ` to ${fmtClock(e.until)}`}`}
              title={`${e.incidentId ?? "alert"}: ${fmtClock(e.start)}${e.open ? " (open)" : `–${fmtClock(e.until)}`}`}
              onClick={() => onSelectEvent(e.key)} />
          ))}
          {!events.length && <span className="cr-lane-none">no alerts in this period</span>}
        </div>
        <span />
        {fault && (
          <>
            <span className="cr-lane-label">fault</span>
            <div className="cr-lane-track">
              <span className="cr-lane-seg fault" style={{ left: pct(fault.start), width: width(fault.start, fault.end) }}
                title={`injected ${fault.label}: ${fmtClock(fault.start)}–${fmtClock(fault.end)}`}>
                <em>{fault.label}</em>
              </span>
            </div>
            <span />
          </>
        )}
      </div>
      <div className="cr-legend" aria-hidden="true">
        <span><i className="sw line" /> {useProb ? "failure probability (log scale)" : "risk ÷ threshold (log scale)"}</span>
        <span><i className="sw dash" /> alert threshold</span>
        <span><i className="sw breach" /> SLO breached (window)</span>
        <span><i className="sw alert" /> alert / incident (click)</span>
        {fault && <span><i className="sw fault" /> injected fault (fault log)</span>}
        <span><i className="sw sel" /> selected window</span>
      </div>
    </div>
  );
}
