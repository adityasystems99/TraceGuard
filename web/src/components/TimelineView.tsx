import { useMemo, useState } from "react";
import {
  CartesianGrid, ComposedChart, Legend, Line, ReferenceArea, ReferenceLine,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { Recorded } from "../types";
import { CRITICAL, FAULT_COLORS, MODEL_LABELS, MODEL_ORDER, TEXT2, fmtTime, modelColor } from "../theme";
import { Card } from "./common";
import { numFmt, legendText } from "../format";

/** Runs of consecutive true values -> [startIndex, endIndex] pairs. */
function runs(mask: boolean[]): [number, number][] {
  const out: [number, number][] = [];
  let s = -1;
  mask.forEach((v, i) => {
    if (v && s < 0) s = i;
    if (!v && s >= 0) {
      out.push([s, i - 1]);
      s = -1;
    }
  });
  if (s >= 0) out.push([s, mask.length - 1]);
  return out;
}

export function TimelineView({ data }: { data: Recorded }) {
  const tl = data.timeline;
  const models = MODEL_ORDER.filter((m) => tl.scores[m]);
  const [model, setModel] = useState(models.includes("transformer") ? "transformer" : models[0]);
  const horizon = Math.round(data.meta.dataset.horizon_s / tl.window_s);
  const thr = tl.thresholds[model];

  const rows = useMemo(
    () =>
      tl.t.map((t, i) => ({
        t,
        score: tl.scores[model]?.[i] ?? null,
        p99: tl.present[i] && tl.frontend_p99_ms[i] > 0 ? tl.frontend_p99_ms[i] : null,
      })),
    [tl, model],
  );

  // incident table: was there an alert in the `horizon` windows before each incident?
  const incidents = useMemo(() => {
    const s = tl.scores[model] ?? [];
    return runs(tl.failing).map(([a, b]) => {
      let first = -1;
      for (let i = Math.max(0, a - horizon); i < a; i++) {
        if ((s[i] ?? -Infinity) >= thr && !tl.failing[i]) {
          first = i;
          break;
        }
      }
      const ep = tl.episodes.find((e) => e.start <= tl.t[a] + tl.window_s && e.end + 180 >= tl.t[a]);
      return { start: tl.t[a], end: tl.t[b] + tl.window_s, lead: first >= 0 ? (a - first) * tl.window_s : null, ep };
    });
  }, [tl, model, thr, horizon]);

  const incidentAreas = runs(tl.failing);
  const warned = incidents.filter((i) => i.lead !== null).length;

  return (
    <>
      <Card
        title="Fault timeline vs early alerts (recorded test period)"
        note={
          <>
            Shaded red = actual SLO incident (frontend p99 &gt; {tl.slo.p99_ms.toFixed(0)} ms, errors &gt;{" "}
            {(tl.slo.error_rate * 100).toFixed(0)}%, or traffic collapse). Coloured bands = injected faults.
            Dashed line = alert threshold chosen on validation data. An alert counts as an early warning if
            it fires in the {horizon * tl.window_s} s before an incident starts.
          </>
        }
      >
        <div className="controls">
          <label>
            Model{" "}
            <select value={model} onChange={(e) => setModel(e.target.value)}>
              {models.map((m) => (
                <option key={m} value={m}>
                  {MODEL_LABELS[m]}
                </option>
              ))}
            </select>
          </label>
          <span className="pill">
            {warned} / {incidents.length} incidents warned
          </span>
        </div>
        <ResponsiveContainer width="100%" height={260}>
          <ComposedChart data={rows} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid stroke="#eee" vertical={false} />
            <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtTime} stroke={TEXT2} fontSize={11} minTickGap={40} />
            <YAxis stroke={TEXT2} fontSize={11} domain={[0, "auto"]} />
            <Tooltip labelFormatter={(t) => fmtTime(Number(t))} formatter={numFmt(3)} />
            {tl.episodes.map((e) => (
              <ReferenceArea key={e.episode} x1={Math.max(e.start, tl.t[0])} x2={Math.min(e.end, tl.t[tl.t.length - 1])}
                fill={FAULT_COLORS[e.fault] ?? "#999"} fillOpacity={0.12} ifOverflow="hidden" />
            ))}
            {incidentAreas.map(([a, b]) => (
              <ReferenceArea key={`i${a}`} x1={tl.t[a]} x2={tl.t[b]} fill={CRITICAL} fillOpacity={0.25} ifOverflow="hidden" />
            ))}
            <ReferenceLine y={thr} stroke={CRITICAL} strokeDasharray="6 4" label={{ value: "alert threshold", fill: TEXT2, fontSize: 10, position: "insideTopRight" }} />
            <Line type="monotone" dataKey="score" name={`${MODEL_LABELS[model]} score`} stroke={modelColor(model)} dot={false} strokeWidth={2} isAnimationActive={false} connectNulls />
            <Legend formatter={legendText} />
          </ComposedChart>
        </ResponsiveContainer>
        <ResponsiveContainer width="100%" height={180}>
          <ComposedChart data={rows} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid stroke="#eee" vertical={false} />
            <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={fmtTime} stroke={TEXT2} fontSize={11} minTickGap={40} />
            <YAxis stroke={TEXT2} fontSize={11} scale="log" domain={[50, "auto"]} allowDataOverflow unit=" ms" />
            <Tooltip labelFormatter={(t) => fmtTime(Number(t))} formatter={numFmt(0, " ms")} />
            <ReferenceLine y={tl.slo.p99_ms} stroke={CRITICAL} strokeDasharray="6 4" label={{ value: "p99 SLO", fill: TEXT2, fontSize: 10, position: "insideTopRight" }} />
            <Line type="monotone" dataKey="p99" name="frontend p99 latency" stroke={TEXT2} dot={false} strokeWidth={1.5} isAnimationActive={false} />
            <Legend formatter={legendText} />
          </ComposedChart>
        </ResponsiveContainer>
        <div className="legend-row">
          {Object.entries(FAULT_COLORS).map(([f, c]) => (
            <span key={f}>
              <i style={{ background: c }} /> {f}
              {tl.unseen_types.includes(f) ? " (unseen in training)" : ""}
            </span>
          ))}
        </div>
      </Card>
      <Card title="Incidents in this period">
        <table>
          <thead>
            <tr><th>incident start</th><th>duration</th><th>fault (target)</th><th>early warning</th></tr>
          </thead>
          <tbody>
            {incidents.map((i) => (
              <tr key={i.start}>
                <td>{fmtTime(i.start)}</td>
                <td>{i.end - i.start} s</td>
                <td>{i.ep ? `${i.ep.fault} (${i.ep.target})` : "no fault logged"}</td>
                <td>{i.lead !== null ? <span className="ok">{i.lead} s ahead</span> : <span className="miss">missed</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </>
  );
}
