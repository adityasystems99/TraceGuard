import { useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Recorded } from "../types";
import { CRITICAL, FAULT_COLORS, TEXT2, WARNING, fmtTime } from "../theme";
import { Card } from "./common";
import { numFmt } from "../format";

// Sequential single-hue ramp (light -> dark blue) for the heatmap.
const RAMP = ["#f4f8fe", "#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"];
const cellColor = (z: number) => RAMP[Math.min(RAMP.length - 1, Math.max(0, Math.floor(z)))];

export function RiskView({ data }: { data: Recorded }) {
  const { t, services, risk } = data.risk;
  const tl = data.timeline;
  const [pos, setPos] = useState(() => {
    // start at the first failing window if there is one
    const i = tl.failing.findIndex(Boolean);
    return i > 6 ? i - 3 : Math.floor(t.length / 2);
  });
  const step = Math.max(1, Math.floor(t.length / 240)); // heatmap columns (downsampled)
  const cols = useMemo(() => t.map((_, i) => i).filter((i) => i % step === 0), [t, step]);
  const active = tl.episodes.find((e) => e.start <= t[pos] && e.end >= t[pos]);
  const bars = services.map((s, j) => ({ service: s, risk: risk[pos][j] })).sort((a, b) => b.risk - a.risk);

  return (
    <>
      <Card
        title="Per-service risk over time"
        note="Risk = how abnormal a service's latency or error rate is versus normal training traffic (robust z-score; 0 = normal, ≥3 = clearly abnormal), from its own spans or from what its callers saw. Click a column to inspect a moment."
      >
        <div className="heatmap" style={{ gridTemplateColumns: `140px repeat(${cols.length}, 1fr)` }}>
          {services.map((s, j) => (
            <div key={s} className="heat-row" style={{ display: "contents" }}>
              <div className="heat-label">{s}</div>
              {cols.map((i) => (
                <div key={i} className={`heat-cell${Math.abs(i - pos) < step ? " sel" : ""}`}
                  style={{ background: cellColor(risk[i][j]) }} title={`${s} @ ${fmtTime(t[i])}: z=${risk[i][j]}`}
                  onClick={() => setPos(i)} />
              ))}
            </div>
          ))}
          <div className="heat-label">SLO incident</div>
          {cols.map((i) => (
            <div key={`f${i}`} className="heat-cell" style={{ background: tl.failing[i] ? CRITICAL : "transparent" }} onClick={() => setPos(i)} />
          ))}
          <div className="heat-label">fault active</div>
          {cols.map((i) => {
            const e = tl.episodes.find((x) => x.start <= t[i] && x.end >= t[i]);
            return <div key={`e${i}`} className="heat-cell" style={{ background: e ? FAULT_COLORS[e.fault] : "transparent" }} title={e ? `${e.fault} on ${e.target}` : ""} onClick={() => setPos(i)} />;
          })}
        </div>
        <div className="ramp-legend">
          <span>0</span>
          {RAMP.map((c) => <i key={c} style={{ background: c }} />)}
          <span>≥7 (z-score)</span>
        </div>
        <input type="range" min={0} max={t.length - 1} value={pos} onChange={(e) => setPos(Number(e.target.value))} className="slider" />
      </Card>
      <Card title={`Risk at ${fmtTime(t[pos])}`}
        note={active ? `Ground truth: ${active.fault} injected into ${active.target}.` : "No fault was being injected at this moment."}>
        <ResponsiveContainer width="100%" height={300}>
          <BarChart data={bars} layout="vertical" margin={{ left: 40, right: 24 }}>
            <CartesianGrid stroke="#eee" horizontal={false} />
            <XAxis type="number" domain={[0, (max: number) => Math.max(6, Math.ceil(max))]} stroke={TEXT2} fontSize={11} />
            <YAxis type="category" dataKey="service" width={150} stroke={TEXT2} fontSize={11} />
            <Tooltip formatter={numFmt(2)} />
            <Bar dataKey="risk" radius={[0, 4, 4, 0]} isAnimationActive={false}>
              {bars.map((b) => (
                <Cell key={b.service} fill={b.risk >= 6 ? CRITICAL : b.risk >= 3 ? WARNING : "#338ced"} />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </Card>
    </>
  );
}
