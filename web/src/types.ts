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
  // newer API versions also send these (older recorded runs may lack them)
  model_version?: string;
  ranking_rule?: string;
  top_signals?: { service: string; signal: string; z: number }[];
  service_caller_p95_ms?: Record<string, number>;
}

/** GET /health of the TraceGuard API (traceguard/serve/app.py). */
export interface ApiHealth {
  status: string;
  model: string | null;
  mode: "model" | "fallback" | null;
  model_version: string | null;
  kafka_connected: boolean;
  buffered_windows: number;
  lookback: number | null;
  seconds_since_last_window: number | null;
  last_error: string | null;
  // production API versions add these (older APIs omit them)
  role?: string;
  pipeline_stalled?: boolean;
  history_size?: number;
}

/** GET /me on the agent (and the API): who the server thinks this user is. */
export interface Principal {
  subject: string;
  name: string;
  roles: string[];
  auth: "oidc" | "none" | string;
}

export interface Recorded {
  meta: MetaFile;
  results: ResultsFile;
  timeline: TimelineFile;
  risk: RiskFile;
  sample: SampleFile;
  demos: DemoFile;
  notes: string;
  incidents: IncidentsFile | null;
  refund: RefundFile | null;
  evaluation: EvalFile | null;
}

export interface BriefClaim { text: string; evidence: string[] }
export interface Brief {
  incident_id: string;
  planner: "llm" | "deterministic";
  severity: "SEV1" | "SEV2" | "SEV3";
  summary: BriefClaim;
  likely_root_cause: { service: string; claims: BriefClaim[] };
  blast_radius: string[];
  affected_customers_estimate: { value: number | null; method: string; evidence: string[] };
  recommended_actions: { action: string; service: string; replicas?: number | null; reason: string; evidence: string[] }[];
  confidence: number;
  evidence: { id: string; kind: string; detail: string }[];
  removed_claims: { where: string; text: string; reason: string }[];
  notes: string[];
}
export interface Incident {
  id: string;
  status: string;
  planner: string | null;
  opened_at: number;
  closed_at: number | null;
  alert: Record<string, unknown>;
  brief: Brief | null;
  audit: { id: number; ts: number; step: number; kind: string; payload: unknown }[];
  approvals: { id: number; action: string; args: Record<string, unknown>; status: string; decided_by: string | null }[];
  tasks: { id: number; title: string; team: string; owner: string; due_at: number; reminded_at: number | null; escalated_at: number | null; status: string }[];
  notifications: { id: number; channel: string; audience: string; body: string; sent_at: number }[];
  postmortem?: string;
  injected?: { fault: string; target: string };
}
export interface IncidentsFile { provenance: Provenance; incidents: Incident[] }

export interface RefundClaimRow {
  claim_id: string; decision: string; score: number; reasons: string[];
  simulated_truth: string; simulated_fraud: boolean;
}
export interface RefundFile {
  provenance: Provenance;
  report: {
    split: { train: number; val: number; test: number };
    signal_sets: Record<"video_only" | "all_signals", Record<string, unknown>>;
  };
  queue: { claims: RefundClaimRow[] };
}

/** results/eval/report.json (`make eval`), wrapped by the exporter. */
export interface RuleScore { n: number; top1: number | null; top3: number | null }
export interface EvalReport {
  run: string;
  models_summary: Record<string, Record<string, { pr_auc?: number; incident_recall?: number }>>;
  early_warning:
    | { skipped: string }
    | { horizon_s: number; buckets: string[];
        models: Record<string, Record<string, { seeds: number; incidents_pooled: number;
          counts: Record<string, number>; median_lead_s_warned: number | null }>> };
  live_demos: { file: string; fault: string; target: string; sustained_lead_s: number | null;
    confident_lead_s: number | null }[];
  root_cause: {
    rules: { skipped: string } | { chosen_on_dev: string; chance_top1: number; method: string;
      descriptions: Record<string, string>; rules: Record<string, Record<string, RuleScore>> };
    rules_source?: string;
    live_agent: { incident: string; agent_root_cause: string | null; injected: string | null;
      correct: boolean }[];
  };
  agent: { planner_note: string; incidents: { incident: string; planner: string; severity: string;
    tool_calls: number; statements_kept: number; statements_removed: number;
    seconds_alert_window_to_brief: number | null; seconds_open_to_brief: number | null;
    approvals_requested: number; approvals_executed: number }[] };
  refundguard: { what: string; test_claims: number;
    signal_sets: Record<"video_only" | "all_signals", Record<string, number>> };
}
export interface EvalFile { provenance: Provenance; report: EvalReport }

/** A request to open one incident on the Incidents tab (from the control room). */
export interface IncidentFocus { id: string; mode: "recorded" | "live"; nonce: number }
