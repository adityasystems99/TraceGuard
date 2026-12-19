// Pure derivations for the control room. Everything here is computed from API / recorded
// predictions; nothing is estimated or filled in when a value is missing.
import type { EvalFile, LivePrediction, Recorded } from "./types";

export type RiskStatus = "normal" | "elevated" | "breached";

export type IconKind = "good" | "warning" | "critical" | "live" | "off" | "clock" | "recorded";
export const STATUS_ICON: Record<RiskStatus, IconKind> = { normal: "good", elevated: "warning", breached: "critical" };

export const STATUS_LABEL: Record<RiskStatus, string> = {
  normal: "Normal",
  elevated: "Elevated risk",
  breached: "SLO breached",
};

/** Breach beats alert: once the SLO is broken, that is the headline. */
export function riskStatus(p: LivePrediction): RiskStatus {
  if (p.slo_breach_now) return "breached";
  if (p.alert) return "elevated";
  return "normal";
}

const SIGNAL_LABEL: Record<string, string> = {
  srv_p95: "p95 latency of its own spans",
  in_p95: "p95 latency seen by its callers",
  srv_err: "error rate of its own spans",
  in_err: "error rate seen by its callers",
};
export const signalLabel = (s: string) => SIGNAL_LABEL[s] ?? s;

/** Window length in seconds: the most common gap between consecutive windows (10 s if unknown). */
export function windowSeconds(h: LivePrediction[]): number {
  const counts = new Map<number, number>();
  for (let i = 1; i < h.length; i++) {
    const d = h[i].window_start - h[i - 1].window_start;
    if (d > 0) counts.set(d, (counts.get(d) ?? 0) + 1);
  }
  let best = 10;
  let n = 0;
  counts.forEach((c, d) => {
    if (c > n) [best, n] = [d, c];
  });
  return best;
}

/** How an alert relates to the SLO, judged only from the windows we have. */
export type BreachRelation =
  | { kind: "preceded"; incidentLeadS: number; firstWindowLeadS: number | null }
  | { kind: "during" }
  | { kind: "none"; horizonS: number }
  | { kind: "pending" };

export interface AlertEvent {
  key: string;
  incidentId: string | null;
  startIndex: number;
  endIndex: number;
  start: number; // window_start of the first window
  end: number; // window_start of the last window
  until: number; // end of the last window (end + window length)
  open: boolean; // still open in the latest window we have
  peakRatio: number | null;
  atStart: LivePrediction;
  breach: BreachRelation;
}

/**
 * First index >= from where an SLO incident starts: 2+ consecutive breaching windows, the
 * dataset's definition (a lone breaching window is a blip, not an incident).
 */
function sloIncidentStart(h: LivePrediction[], from: number): number {
  for (let i = Math.max(0, from); i + 1 < h.length; i++) if (h[i].slo_breach_now && h[i + 1].slo_breach_now) return i;
  return -1;
}

function relation(h: LivePrediction[], s: number, e: number, windowS: number): BreachRelation {
  const horizonS = h[s].horizon_s;
  if (h[s].slo_breach_now) return { kind: "during" };
  const limit = h[e].window_start + horizonS; // a breach later than this is not "after this alert"
  const inc = sloIncidentStart(h, s + 1);
  if (inc >= 0 && h[inc].window_start <= limit) {
    const single = h.findIndex((p, i) => i > s && p.slo_breach_now);
    return { kind: "preceded", incidentLeadS: h[inc].window_start - h[s].window_start,
      firstWindowLeadS: single >= 0 && single < inc ? h[single].window_start - h[s].window_start : null };
  }
  const last = h[h.length - 1].window_start;
  // the last window must be past the limit, and its breach state must be settled (needs the next window)
  if (last - windowS < limit) return { kind: "pending" };
  return { kind: "none", horizonS };
}

/**
 * Alerts as the API's alert policy reported them: one event per incident id; alert windows
 * without an incident id (older APIs) become their own events.
 */
export function alertEvents(h: LivePrediction[]): AlertEvent[] {
  if (!h.length) return [];
  const windowS = windowSeconds(h);
  const spans: { id: string | null; s: number; e: number }[] = [];
  const byId = new Map<string, { s: number; e: number }>();
  h.forEach((p, i) => {
    if (p.incident_id) {
      const sp = byId.get(p.incident_id);
      if (sp) sp.e = i;
      else byId.set(p.incident_id, { s: i, e: i });
    }
  });
  byId.forEach((v, id) => spans.push({ id, ...v }));
  let run = -1;
  h.forEach((p, i) => {
    const loose = p.alert && !p.incident_id;
    if (loose && run < 0) run = i;
    if ((!loose || i === h.length - 1) && run >= 0) {
      spans.push({ id: null, s: run, e: loose ? i : i - 1 });
      run = -1;
    }
  });
  const lastIdx = h.length - 1;
  return spans
    .sort((a, b) => a.s - b.s)
    .map(({ id, s, e }) => {
      const ratios = h.slice(s, e + 1).map((p) => p.risk_ratio ?? (p.failure_probability != null ? p.failure_probability / p.threshold : null))
        .filter((x): x is number => x != null);
      const open = e === lastIdx && (id ? h[lastIdx].incident_id === id : h[lastIdx].alert);
      return {
        key: id ?? `alert-${h[s].window_start}`, incidentId: id, startIndex: s, endIndex: e,
        start: h[s].window_start, end: h[e].window_start, until: h[e].window_start + windowS, open,
        peakRatio: ratios.length ? Math.max(...ratios) : null, atStart: h[s],
        breach: relation(h, s, e, windowS),
      };
    });
}

export function breachText(b: BreachRelation): { text: string; sub?: string; tone: "ok" | "miss" | "muted" } {
  switch (b.kind) {
    case "preceded":
      return { text: `Preceded the SLO incident by ${b.incidentLeadS} s`, tone: "ok",
        sub: b.firstWindowLeadS != null ? `A single breaching window came ${b.firstWindowLeadS} s after the alert; the incident (2+ breaching windows in a row) began ${b.incidentLeadS} s after.` : undefined };
    case "during":
      return { text: "Opened while the SLO was already breached (no early warning)", tone: "miss" };
    case "none":
      return { text: `No SLO breach followed within ${b.horizonS} s of its end`, tone: "muted" };
    case "pending":
      return { text: "Too early to tell whether a breach follows", tone: "muted" };
  }
}

/** Ratio of the score to its alert threshold (1 = at the threshold). */
export function riskRatio(p: LivePrediction): number | null {
  if (p.risk_ratio != null) return p.risk_ratio;
  return p.failure_probability != null && p.threshold > 0 ? p.failure_probability / p.threshold : null;
}

export interface SloLimits { p99_ms: number; error_rate: number; min_rps: number }

/** The frontend SLO from the recorded dataset config (the API applies the same rule). */
export function sloLimits(r: Recorded | null): SloLimits | null {
  const slo = r?.timeline?.slo;
  const w = r?.timeline?.window_s;
  return slo && w ? { p99_ms: slo.p99_ms, error_rate: slo.error_rate, min_rps: slo.min_count / w } : null;
}

/** Which SLO conditions a window breaks (needs the limits). */
export function breachReasons(p: LivePrediction, slo: SloLimits | null): string[] {
  if (!slo) return [];
  const out: string[] = [];
  if (p.frontend_p99_ms > slo.p99_ms) out.push(`frontend p99 ${fmtMs(p.frontend_p99_ms)} is above ${fmtMs(slo.p99_ms)}`);
  if (p.frontend_error_rate > slo.error_rate) out.push(`frontend errors ${fmtPct(p.frontend_error_rate)} are above ${fmtPct(slo.error_rate)}`);
  if (p.frontend_rps < slo.min_rps) out.push(`frontend traffic ${p.frontend_rps.toFixed(1)} req/s is below ${slo.min_rps.toFixed(1)} req/s`);
  return out;
}

/** Dev-set top-1 accuracy of a root-cause ranking rule, from the eval report (null if absent). */
export function ruleBaseRate(ev: EvalFile | null, rule: string | undefined): number | null {
  const rules = ev?.report.root_cause.rules;
  if (!rules || !rule || "skipped" in rules) return null;
  return rules.rules[rule]?.["dev (train+val)"]?.top1 ?? null;
}

export interface DemoSession {
  history: LivePrediction[];
  fault: string | null;
  target: string | null;
  faultStart: number | null;
  faultEnd: number | null;
}

/** A recorded `make demo` run, with its injected fault (ground truth from the fault log). */
export function demoSession(run: Recorded["demos"]["runs"][number]): DemoSession {
  const m = run.summary;
  const num = (k: string) => (typeof m[k] === "number" ? (m[k] as number) : null);
  const str = (k: string) => (typeof m[k] === "string" ? (m[k] as string) : null);
  return { history: run.timeline, fault: str("fault"), target: str("target"), faultStart: num("fault_start"), faultEnd: num("fault_end") };
}

/** Risk as a multiple of the threshold: 2 significant digits below 1 (0.0035×), else 1 decimal. */
export const fmtRatio = (r: number | null | undefined) =>
  r == null || !Number.isFinite(r) ? "N/A" : r >= 10 ? `${r.toFixed(0)}×` : r >= 1 ? `${r.toFixed(1)}×` : `${Number(r.toPrecision(2))}×`;
export const fmtMs = (v: number | null | undefined) =>
  v == null || !Number.isFinite(v) ? "N/A" : v < 10 ? `${v.toFixed(2)} ms` : `${Math.round(v).toLocaleString()} ms`;
export const fmtPct = (v: number | null | undefined, digits = 1) =>
  v == null || !Number.isFinite(v) ? "N/A" : `${(v * 100).toFixed(digits)}%`;
export const fmtClock = (unix: number) =>
  new Date(unix * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
export const fmtDateTime = (unix: number) =>
  new Date(unix * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
export function fmtAgo(seconds: number): string {
  if (seconds < 1) return "just now";
  if (seconds < 90) return `${Math.round(seconds)} s ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`;
  return `${Math.round(seconds / 3600)} h ago`;
}
