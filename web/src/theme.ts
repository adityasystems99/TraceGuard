// Validated categorical palette (fixed order, never cycled) + reserved status colors.
export const SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
export const CRITICAL = "#dc3c3d";
export const WARNING = "#fbb315";
export const GOOD = "#0aac23";
export const TEXT2 = "#666666";

/** Control-room (dark) chart chrome. The series blue is the validated dark step of SERIES[0]
 * (checked with the dataviz validator against the dark card surface). */
export const DARK = {
  surface: "#12181c",
  ink: "#e8edf0",
  ink2: "#a3adb5",
  grid: "#26313a",
  axis: "#46525c",
  series: "#338ced",
};

export const FAULT_COLORS: Record<string, string> = {
  "net-delay": SERIES[0],
  "cpu-stress": SERIES[1],
  "pod-failure": SERIES[2],
  "net-loss": SERIES[3],
  "mem-stress": SERIES[4],
};

export const MODEL_LABELS: Record<string, string> = {
  slo_rule: "Static SLO-proximity rule",
  zscore_rule: "Static z-score rule",
  iforest: "Isolation Forest",
  lstm: "LSTM",
  gru: "GRU",
  transformer: "Call-graph Transformer (pre-trained + fine-tuned)",
  transformer_nopretrain: "Ablation: no pre-training",
  transformer_nograph: "Ablation: no call-graph attention",
};

export const MODEL_ORDER = Object.keys(MODEL_LABELS);
export const modelColor = (m: string) => SERIES[MODEL_ORDER.indexOf(m) % SERIES.length];

export const fmtTime = (unix: number) =>
  new Date(unix * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
