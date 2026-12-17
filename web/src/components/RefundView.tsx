import { useState } from "react";
import type { RefundFile } from "../types";
import { Card } from "./common";

const LABEL: Record<string, string> = {
  approve: "approve", request_live_recording: "ask for live recording", human_review: "send to a person",
};
const ROWS: [string, string][] = [
  ["AUROC of the score", "auroc"], ["Flagged precision", "flagged_precision"], ["Flagged recall", "flagged_recall"],
  ["Honest claims flagged (friction)", "honest_friction_rate"], ["Honest claims sent to a person", "honest_review_rate"],
  ["… of which by hard rules", "honest_review_beyond_score_rate"], ["Fraudulent claims approved", "fraud_approved_rate"],
];

export function RefundView({ data }: { data: RefundFile | null }) {
  const [filter, setFilter] = useState("all");
  if (!data) return <Card title="RefundGuard"><p className="muted">No RefundGuard export found. Run <code>python -m traceguard.refundguard.evaluate</code> and the exporter.</p></Card>;
  const r = data.report;
  const v = r.signal_sets.video_only, a = r.signal_sets.all_signals;
  const claims = data.queue.claims.filter((c) => filter === "all" || c.decision === filter);
  return (
    <>
      <Card title="RefundGuard: refund claims with video evidence" note={<>SYNTHETIC claims from our own simulator: these numbers show the method behaves as designed under the simulator's assumptions, not accuracy on real customers. There is <strong>no reject decision</strong>: the worst outcome is a person's review.</>}>
        <table><thead><tr><th>test metric ({r.split.test} claims)</th><th>video signals only</th><th>all signals</th></tr></thead>
          <tbody>{ROWS.map(([label, k]) => <tr key={k}><td>{label}</td><td>{String(v[k] ?? "–")}</td><td>{String(a[k] ?? "–")}</td></tr>)}</tbody></table>
      </Card>
      <Card title="Review queue" note="Simulator label = what the generator made the claim; a real reviewer would not see it. It is shown so you can judge the decisions.">
        <div className="controls">
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="all">all decisions</option>
            {Object.keys(LABEL).map((d) => <option key={d} value={d}>{LABEL[d]}</option>)}
          </select>
          <span className="pill">{claims.length} claims</span>
        </div>
        <div className="table-wrap"><table>
          <thead><tr><th>claim</th><th>decision</th><th>score</th><th>why</th><th>simulator label</th></tr></thead>
          <tbody>{claims.map((c) => (
            <tr key={c.claim_id}>
              <td>{c.claim_id}</td>
              <td><span className={`decision ${c.decision}`}>{LABEL[c.decision]}</span></td>
              <td>{c.score.toFixed(2)}</td>
              <td className="wrap">{c.reasons.join("; ")}</td>
              <td>{c.simulated_truth}</td>
            </tr>
          ))}</tbody>
        </table></div>
      </Card>
    </>
  );
}
