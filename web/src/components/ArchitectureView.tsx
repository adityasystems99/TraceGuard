import type { Recorded } from "../types";
import { SERIES, TEXT2 } from "../theme";
import { Card } from "./common";

const PIPELINE = [
  { title: "Online Boutique on kind", body: "10 microservices, 30 simulated shoppers, Kubernetes probes and restarts" },
  { title: "OpenTelemetry Collector", body: "receives spans, fans out to Jaeger (humans) and Kafka (model)" },
  { title: "Kafka topic otlp_spans", body: "durable span log; training and serving read it independently" },
  { title: "10 s windows", body: "per service: count, errors, p50/p95/p99 (own spans + what callers saw)" },
  { title: "Call-graph Transformer", body: "attention across services (masked by the call graph) and across 3 min of time" },
  { title: "FastAPI · Prometheus · Grafana", body: "/predict /metrics /health; alert fires before the SLO breaks" },
];

/** Layered layout of the call graph learned from training traffic. */
function CallGraph({ services, edges }: { services: string[]; edges: { from: string; to: string }[] }) {
  const depth: Record<string, number> = { frontend: 0 };
  for (let k = 0; k < 4; k++)
    for (const e of edges) if (depth[e.from] !== undefined) depth[e.to] = Math.max(depth[e.to] ?? 0, depth[e.from] + 1);
  const layers: string[][] = [];
  services.forEach((s) => (layers[depth[s] ?? 1] ??= []).push(s));
  const W = 960, H = 50 + layers.length * 95;
  const maxN = Math.max(...layers.map((l) => l?.length ?? 0));
  const bw = Math.min(156, W / (maxN + 1) - 14);
  const pos: Record<string, [number, number]> = {};
  layers.forEach((layer, d) => layer.forEach((s, i) => (pos[s] = [((i + 1) * W) / (layer.length + 1), 45 + d * 95])));
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="graph" role="img" aria-label="Service call graph">
      <defs>
        <marker id="arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 0 L 10 5 L 0 10 z" fill="#999" />
        </marker>
      </defs>
      {edges.map((e) => {
        const [x1, y1] = pos[e.from], [x2, y2] = pos[e.to];
        return <line key={e.from + e.to} x1={x1} y1={y1 + 16} x2={x2} y2={y2 - 18} stroke="#bbb" strokeWidth={1.5} markerEnd="url(#arrow)" />;
      })}
      {services.map((s, i) => (
        <g key={s} transform={`translate(${pos[s][0]},${pos[s][1]})`}>
          <rect x={-bw / 2} y={-16} width={bw} height={32} rx={8} fill="#fff" stroke={SERIES[i % SERIES.length]} strokeWidth={2} />
          <text textAnchor="middle" dy={4} fontSize={bw < 130 ? 11 : 12} fill="#191919">{s.replace("service", "")}</text>
        </g>
      ))}
      <text x={8} y={H - 8} fontSize={11} fill={TEXT2}>Edges = caller → callee, learned from training-period client spans. The Transformer's spatial attention may only follow these links.</text>
    </svg>
  );
}

export function ArchitectureView({ data }: { data: Recorded }) {
  return (
    <>
      <Card title="Pipeline">
        <div className="pipeline">
          {PIPELINE.map((p, i) => (
            <div key={p.title} className="stage">
              <div className="stage-num" style={{ background: SERIES[i % SERIES.length] }}>{i + 1}</div>
              <strong>{p.title}</strong>
              <p>{p.body}</p>
            </div>
          ))}
        </div>
      </Card>
      <Card title="Service call graph (from recorded traces)">
        <CallGraph services={data.meta.services} edges={data.meta.call_graph} />
      </Card>
    </>
  );
}
