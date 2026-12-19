import type { EvalFile, IncidentsFile, Recorded, RefundFile } from "./types";
import { getJson as fetchJson, request } from "./http";

const base = import.meta.env.BASE_URL;

async function getJson<T>(name: string): Promise<T> {
  try {
    return await fetchJson<T>(`${base}data/${name}`, { trackSignin: false });
  } catch (e) {
    throw new Error(`${name}: ${(e as Error).message}`);
  }
}

async function getText(name: string): Promise<string> {
  try {
    const r = await request(`${base}data/${name}`, { trackSignin: false });
    // an SPA fallback answers a missing file with index.html: do not render that as notes
    if ((r.headers.get("content-type") ?? "").includes("html")) throw new Error("not found (got an HTML page)");
    return await r.text();
  } catch (e) {
    throw new Error(`${name}: ${(e as Error).message}`);
  }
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
    getText("interview_notes.md"),
  ]);
  // optional files (older exports may not have them)
  const [incidents, refund, evaluation] = await Promise.all([
    getJson<IncidentsFile>("incidents.json").catch(() => null),
    getJson<RefundFile>("refundguard.json").catch(() => null),
    getJson<EvalFile>("eval.json").catch(() => null),
  ]);
  return { meta, results, timeline, risk, sample, demos, notes, incidents, refund, evaluation };
}
