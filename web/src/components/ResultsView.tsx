import type { EvalFile } from "../types";
import { Card } from "./common";

const f3 = (v: number | null | undefined) => (v == null ? "–" : v.toFixed(3));

/** The `make eval` report: every number is read from results/eval/report.json. */
export function ResultsView({ data }: { data: EvalFile | null }) {
  if (!data) {
    return <Card title="Evaluation report"><p className="muted">No evaluation export found. Run <code>make eval</code>, then the exporter.</p></Card>;
  }
  const r = data.report;
  const ew = r.early_warning;
  const rules = r.root_cause.rules;
  const rg = r.refundguard;
  return (
    <>
      <Card title="Prediction quality (mean over seeds)" note="AUPRC = area under the precision-recall curve of the window-level risk score. Incident recall = share of SLO incidents warned about inside the horizon.">
        <div className="table-wrap"><table>
          <thead><tr><th>model</th><th>test AUPRC</th><th>test incident recall</th><th>unseen-fault AUPRC</th><th>unseen-fault incident recall</th></tr></thead>
          <tbody>{Object.entries(r.models_summary).map(([m, s]) => (
            <tr key={m}><td>{m}</td><td>{f3(s.test?.pr_auc)}</td><td>{f3(s.test?.incident_recall)}</td>
              <td>{f3(s.test_unseen?.pr_auc)}</td><td>{f3(s.test_unseen?.incident_recall)}</td></tr>
          ))}</tbody>
        </table></div>
      </Card>

      <Card title="Early warning: how long before each incident did the alert fire?" note={"skipped" in ew ? undefined : `Horizon ${ew.horizon_s} s. Recomputed per incident from the saved scores with each model's own threshold, pooled over seeds (every seed sees the same incidents). Small test sets: 4 incidents with seen fault types, 8 with unseen ones.`}>
        {"skipped" in ew ? <p className="muted">Skipped: {ew.skipped}.</p> : (
          <div className="table-wrap"><table>
            <thead><tr><th>model</th><th>split (incidents)</th>{ew.buckets.map((b) => <th key={b}>{b}</th>)}<th>median lead, warned</th></tr></thead>
            <tbody>{Object.entries(ew.models).flatMap(([m, per]) => Object.entries(per).map(([split, d]) => (
              <tr key={m + split}><td>{m}</td><td>{split} ({d.incidents_pooled})</td>
                {ew.buckets.map((b) => <td key={b}>{d.counts[b]}</td>)}
                <td>{d.median_lead_s_warned == null ? "–" : `${d.median_lead_s_warned} s`}</td></tr>
            )))}</tbody>
          </table></div>
        )}
        <h4>Live demos (<code>make demo</code>)</h4>
        <ul>{r.live_demos.map((d) => (
          <li key={d.file}>{d.fault} on {d.target}: sustained alert {d.sustained_lead_s ?? "–"} s, confident alert {d.confident_lead_s ?? "–"} s before the SLO incident <span className="muted">({d.file})</span></li>
        ))}</ul>
      </Card>

      <Card title="Root cause: is the injected service ranked first?" note={"skipped" in rules ? undefined : <>The rule is chosen on dev incidents only; test and unseen-fault rows are reported, never used to choose. Chance top-1 = {rules.chance_top1.toFixed(2)}. Source: {r.root_cause.rules_source}.</>}>
        {"skipped" in rules ? <p className="muted">Ranking rules skipped: {rules.skipped}.</p> : (
          <>
            <p>Chosen on dev: <strong>{rules.chosen_on_dev}</strong>: {rules.descriptions[rules.chosen_on_dev]}.</p>
            <div className="table-wrap"><table>
              <thead><tr><th>rule</th><th>split</th><th>incidents</th><th>top-1</th><th>top-3</th></tr></thead>
              <tbody>{Object.entries(rules.rules).flatMap(([name, regs]) => Object.entries(regs).map(([reg, x]) => (
                <tr key={name + reg}><td>{name}</td><td>{reg}</td><td>{x.n}</td><td>{f3(x.top1)}</td><td>{f3(x.top3)}</td></tr>
              )))}</tbody>
            </table></div>
          </>
        )}
        <h4>Incident agent in live demos</h4>
        <ul>{r.root_cause.live_agent.map((x) => (
          <li key={x.incident}>{x.incident}: named <strong>{x.agent_root_cause ?? "–"}</strong>, injected {x.injected ?? "unknown"}: <span className={x.correct ? "ok" : "miss"}>{x.correct ? "correct" : "miss"}</span></li>
        ))}</ul>
      </Card>

      <Card title="Incident agent (recorded live incidents)" note={<>{r.agent.planner_note}. Statements = summary + root-cause claims + actions + customer estimate, each checked against evidence gathered in that incident.</>}>
        <div className="table-wrap"><table>
          <thead><tr><th>incident</th><th>planner</th><th>severity</th><th>tool calls</th><th>statements kept / removed</th><th>alert window → brief</th><th>incident opened → brief</th><th>approvals requested / executed</th></tr></thead>
          <tbody>{r.agent.incidents.map((x) => (
            <tr key={x.incident}><td>{x.incident}</td><td>{x.planner}</td><td>{x.severity}</td><td>{x.tool_calls}</td>
              <td>{x.statements_kept} / {x.statements_removed}</td>
              <td>{x.seconds_alert_window_to_brief ?? "–"} s</td><td>{x.seconds_open_to_brief ?? "–"} s</td>
              <td>{x.approvals_requested} / {x.approvals_executed}</td></tr>
          ))}</tbody>
        </table></div>
      </Card>

      <Card title="RefundGuard (SYNTHETIC claims)" note={<>{rg.what}. Details and the review queue are on the Refund queue tab.</>}>
        <table>
          <thead><tr><th>test metric ({rg.test_claims} claims)</th><th>video signals only</th><th>all signals</th></tr></thead>
          <tbody>{Object.keys(rg.signal_sets.video_only).map((k) => (
            <tr key={k}><td>{k.replace(/_/g, " ")}</td><td>{rg.signal_sets.video_only[k]}</td><td>{rg.signal_sets.all_signals[k]}</td></tr>
          ))}</tbody>
        </table>
      </Card>
    </>
  );
}
