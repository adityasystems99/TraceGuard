// Shapes of the JSON files written by scripts/export_dashboard_data.py (real run artifacts).

export interface Provenance {
  kind: "recorded";
  run: string;
  source: string;
  exported_at: string;
}

export interface Stat {
  mean: number;
  std: number;
  n: number;
}

export interface SplitSummary {
  [metric: string]: Stat | number | null | undefined;
}

export interface ModelSummary {
  seeds: number[];
  params: number | null;
  train_seconds: number;
  infer_ms_p50: number | null;
  infer_ms_p95: number | null;
  val?: SplitSummary;
  test?: SplitSummary;
  test_unseen?: SplitSummary;
}

export interface ResultsFile {
  provenance: Provenance;
  models: string[];
  summary: Record<string, ModelSummary>;
}

export interface Episode {
  episode: string;
  fault: string;
  target: string;
  start: number;
  end: number;
}

export interface TimelineFile {
  provenance: Provenance;
  window_s: number;
  t: number[];
  frontend_p99_ms: number[];
  frontend_error_rate: number[];
  frontend_rps: number[];
  present: boolean[];
  failing: boolean[];
  seen_mask: boolean[];
  unseen_mask: boolean[];
  scores: Record<string, (number | null)[]>;
  thresholds: Record<string, number>;
  episodes: Episode[];
  slo: { p99_ms: number; error_rate: number; min_count: number };
  unseen_types: string[];
}

export interface RiskFile {
  provenance: Provenance;
  t: number[];
  services: string[];
  risk: number[][];
}

export interface MetaFile {
  provenance: Provenance;
  dataset: {
    windows: number;
    hours: number;
    episodes: number;
    incidents: number;
    failing_windows: number;
    present_fraction: number;
    lookback_s: number;
    horizon_s: number;
    slo: Record<string, number>;
    splits: Record<string, { samples: number; positives: number; negatives: number; positive_rate: number | null; hours_span: number }>;
    per_fault: { fault: string; episodes: number; with_incident: number; median_s_to_first_breach: number | null }[];
    split_time_ranges: Record<string, { start: number; end: number }>;
  };
  collection: { run: string; hours: number; start: number; end?: number; seen: string[]; unseen: string[] };
  services: string[];
  call_graph: { from: string; to: string }[];
}

export interface SampleFile {
  provenance: Provenance;
  sample: null | {
    incident_start: number;
    t: number[];
    frontend_p99_ms: number[];
    per_service: Record<string, Record<string, number[]>>;
  };
}

export interface DemoFile {
  provenance: Provenance;
  runs: { summary: Record<string, unknown>; timeline: LivePrediction[] }[];
}

export interface LivePrediction {
  window_start: number;
  failure_probability: number | null;
  risk_ratio?: number;
  mode?: "model" | "fallback";
  incident_id?: string | null;
  suspects?: { service: string; score: number; signal: string }[];
  alert: boolean;
  threshold: number;
  horizon_s: number;
  frontend_p99_ms: number;
  frontend_error_rate: number;
  frontend_rps: number;
  slo_breach_now: boolean;
  estimated_seconds_to_failure: number | null;
  service_risk: Record<string, number>;
  service_p95_ms: Record<string, number>;
  mitigation: { service: string; symptom: string; suggestion: string };
  inference_seconds: number;
}

export interface Recorded {
  meta: MetaFile;
  results: ResultsFile;
  timeline: TimelineFile;
  risk: RiskFile;
  sample: SampleFile;
  demos: DemoFile;
  notes: string;
}
