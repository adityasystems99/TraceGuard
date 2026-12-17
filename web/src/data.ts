import type { EvalFile, IncidentsFile, LivePrediction, Recorded, RefundFile } from "./types";

const base = import.meta.env.BASE_URL;

async function getJson<T>(name: string): Promise<T> {
  const r = await fetch(`${base}data/${name}`);
  if (!r.ok) throw new Error(`${name}: HTTP ${r.status}`);
  return (await r.json()) as T;
}

/** Load the recorded-run artifacts exported from a real pipeline run. */
export async function loadRecorded(): Promise<Recorded> {
  const [meta, results, timeline, risk, sample, demos, notes] = await Promise.all([
    getJson<Recorded["meta"]>("meta.json"),
    getJson<Recorded["results"]>("results.json"),
    getJson<Recorded["timeline"]>("timeline.json"),
    getJson<Recorded["risk"]>("service_risk.json"),
    getJson<Recorded["sample"]>("sample_windows.json"),
    getJson<Recorded["demos"]>("demo_runs.json"),
    fetch(`${base}data/interview_notes.md`).then((r) => r.text()),
  ]);
  // optional files (older exports may not have them)
  const [incidents, refund, evaluation] = await Promise.all([
    getJson<IncidentsFile>("incidents.json").catch(() => null),
    getJson<RefundFile>("refundguard.json").catch(() => null),
    getJson<EvalFile>("eval.json").catch(() => null),
  ]);
  return { meta, results, timeline, risk, sample, demos, notes, incidents, refund, evaluation };
}

/** Live API base URL: build-time VITE_API_URL, overridable in the UI (saved in localStorage). */
export function defaultApiUrl(): string {
  return localStorage.getItem("tg_api_url") || import.meta.env.VITE_API_URL || "";
}

export async function fetchHealth(api: string): Promise<Record<string, unknown>> {
  const r = await fetch(`${api.replace(/\/$/, "")}/health`);
  if (!r.ok) throw new Error(`health: HTTP ${r.status}`);
  return r.json();
}

export async function fetchPrediction(api: string): Promise<LivePrediction | { warming: string }> {
  const r = await fetch(`${api.replace(/\/$/, "")}/predict`);
  if (r.status === 503) return { warming: (await r.json()).detail as string };
  if (!r.ok) throw new Error(`predict: HTTP ${r.status}`);
  return r.json();
}
