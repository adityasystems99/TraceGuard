import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ErrorBar, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Recorded } from "../types";
import { MODEL_LABELS, SERIES, TEXT2 } from "../theme";
import { Card } from "./common";
import { fmtStat, isStat, numFmt, legendText } from "../format";

const SPLITS = { test: "Test (seen fault types)", test_unseen: "Test (unseen fault types)", val: "Validation" } as const;
type SplitKey = keyof typeof SPLITS;

export function ModelsView({ data }: { data: Recorded }) {
  const { models, summary } = data.results;
  const [split, setSplit] = useState<SplitKey>("test");

  const chart = models.map((m) => {
    const seen = summary[m].test?.pr_auc;
    const unseen = summary[m].test_unseen?.pr_auc;
    return {
      model: MODEL_LABELS[m].replace("Call-graph Transformer (pre-trained + fine-tuned)", "Transformer").replace("Ablation: ", "abl: "),
      seen: isStat(seen) ? seen.mean : null,
      seenErr: isStat(seen) ? seen.std : 0,
      unseen: isStat(unseen) ? unseen.mean : null,
      unseenErr: isStat(unseen) ? unseen.std : 0,
    };
  });

  return (
    <>
      <Card title="AUPRC: seen vs unseen fault types"
        note="Area under the precision–recall curve on the held-out test period (mean ± std over seeds). Higher is better; with rare failures this is stricter than accuracy or ROC-AUC.">
        <ResponsiveContainer width="100%" height={300}>
          <BarChart data={chart} margin={{ top: 8, right: 16, left: 0, bottom: 60 }}>
            <CartesianGrid stroke="#eee" vertical={false} />
            <XAxis dataKey="model" angle={-25} textAnchor="end" interval={0} stroke={TEXT2} fontSize={11} />
            <YAxis domain={[0, 1]} stroke={TEXT2} fontSize={11} />
            <Tooltip formatter={numFmt(3)} />
            <Legend verticalAlign="top" formatter={legendText} />
            <Bar dataKey="seen" name="test: seen fault types" fill={SERIES[0]} radius={[4, 4, 0, 0]} isAnimationActive={false}>
              <ErrorBar dataKey="seenErr" stroke={TEXT2} width={4} />
            </Bar>
            <Bar dataKey="unseen" name="test: unseen fault types" fill={SERIES[1]} radius={[4, 4, 0, 0]} isAnimationActive={false}>
              <ErrorBar dataKey="unseenErr" stroke={TEXT2} width={4} />
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </Card>
      <Card title="All metrics (same splits, same metric code for every model)"
        note="Thresholds are picked on validation (max F1) and frozen. Incidents warned = share of SLO incidents with an alert in the 60 s before onset. Root-cause = suspected service at the first alert equals the injected target (chance 10%). Time-to-failure is only estimated by the Transformer family. Latency = scoring one window on CPU.">
        <div className="controls">
          {(Object.keys(SPLITS) as SplitKey[]).map((k) => (
            <button key={k} className={split === k ? "tab active" : "tab"} onClick={() => setSplit(k)}>
              {SPLITS[k]}
            </button>
          ))}
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>model</th><th>AUPRC</th><th>AUROC</th><th>precision</th><th>recall</th><th>F1</th>
                <th>incidents warned</th><th>median lead (s)</th><th>false alarms / h</th>
                <th>root-cause acc.</th><th>TTF MAE (s)</th><th>infer ms (p50)</th><th>train s</th>
              </tr>
            </thead>
            <tbody>
              {models.map((m) => {
                const s = summary[m][split] ?? {};
                return (
                  <tr key={m} className={m === "transformer" ? "highlight" : ""}>
                    <td>{MODEL_LABELS[m]}</td>
                    <td>{fmtStat(s.pr_auc)}</td>
                    <td>{fmtStat(s.roc_auc)}</td>
                    <td>{fmtStat(s.precision, "num", 2)}</td>
                    <td>{fmtStat(s.recall, "num", 2)}</td>
                    <td>{fmtStat(s.f1, "num", 2)}</td>
                    <td>{fmtStat(s.incident_recall, "pct")}</td>
                    <td>{fmtStat(s.median_lead_s, "int")}</td>
                    <td>{fmtStat(s.false_alarms_per_hour, "num", 1)}</td>
                    <td>{fmtStat(s.root_cause_accuracy, "pct")}</td>
                    <td>{fmtStat(s.ttf_mae_s, "int")}{isStat(s.ttf_naive_mae_s) ? ` (naive ${s.ttf_naive_mae_s.mean.toFixed(0)})` : ""}</td>
                    <td>{summary[m].infer_ms_p50 != null ? summary[m].infer_ms_p50!.toFixed(2) : "–"}</td>
                    <td>{summary[m].train_seconds.toFixed(1)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
