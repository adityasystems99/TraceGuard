import { useEffect, useState } from "react";
import type { ApiHealth, LivePrediction } from "./types";
import { HttpError, getJson, readJson, request } from "./http";
import { isLocalDemo } from "./config";

/** Connection phase of the live feed, as shown to the user. */
export type FeedPhase = "idle" | "connecting" | "live" | "warming" | "stale" | "disconnected" | "signin" | "forbidden";

export interface LiveFeed {
  phase: FeedPhase;
  health: ApiHealth | null;
  latest: LivePrediction | null;
  /** Predictions: the API's recent history (GET /history) if it has one, then every new window. */
  history: LivePrediction[];
  /** "api" when GET /history filled the timeline, "page" when it only holds windows seen by this page. */
  historyFrom: "api" | "page";
  warming: string | null;
  lastOk: number | null; // ms since epoch of the last successful poll
  error: string | null;
  failures: number; // consecutive failed polls
  nextRetryAt: number | null; // ms since epoch
  retry: () => void;
}

const POLL_MS = 3000;
const TIMEOUT_MS = 5000;
const MAX_BACKOFF_MS = 30000;
export const KEEP_WINDOWS = 360; // one hour of 10 s windows
/** No new telemetry window for this long = stale (3 windows of 10 s). */
export const STALE_AFTER_S = 30;

interface State {
  health: ApiHealth | null;
  history: LivePrediction[];
  historyFrom: "api" | "page";
  warming: string | null;
  lastOk: number | null;
  error: string | null;
  failures: number;
  nextRetryAt: number | null;
  /** Set on 401/403: polling stops until the user retries (no blind retry loop). */
  blocked: "signin" | "forbidden" | null;
}

const EMPTY: State = {
  health: null, history: [], historyFrom: "page", warming: null, lastOk: null, error: null, failures: 0,
  nextRetryAt: null, blocked: null,
};

function isPrediction(x: unknown): x is LivePrediction {
  const p = x as LivePrediction | null;
  return !!p && typeof p === "object" && typeof p.window_start === "number" && typeof p.threshold === "number";
}

/**
 * GET /history answers a list of predictions, oldest first. Accept a bare array or an object
 * wrapping it, drop anything that is not a prediction, sort and de-duplicate by window.
 */
export function parseHistory(body: unknown): LivePrediction[] {
  const o = body as Record<string, unknown> | null;
  const list = Array.isArray(body) ? body
    : o && typeof o === "object" ? (o.history ?? o.predictions ?? o.items ?? []) : [];
  if (!Array.isArray(list)) return [];
  return mergeHistory([], list.filter(isPrediction));
}

/** Old + new windows, sorted, one per window_start (the newer copy wins), capped. */
export function mergeHistory(old: LivePrediction[], add: LivePrediction[]): LivePrediction[] {
  const byWindow = new Map<number, LivePrediction>();
  for (const p of [...old, ...add]) byWindow.set(p.window_start, p);
  return [...byWindow.values()].sort((a, b) => a.window_start - b.window_start).slice(-KEEP_WINDOWS);
}

/**
 * Poll GET /health and GET /predict; on connect, fill the timeline once from GET /history
 * (older APIs answer 404: then the timeline starts empty). Every request has a timeout; after a
 * failure the next attempt waits with exponential backoff and jitter (3 s doubling to 30 s).
 * 401/403 stop polling until `retry()`: retrying cannot fix a missing sign-in or role.
 */
export function useLiveFeed(api: string): LiveFeed {
  const [s, setS] = useState<State>(EMPTY);
  const [attempt, setAttempt] = useState(0);
  const [prevKey, setPrevKey] = useState(api);
  if (api !== prevKey) {
    // a different API: drop the old session (state reset during render, React's recommended way)
    setPrevKey(api);
    setS(EMPTY);
  }

  useEffect(() => {
    if (!api) return;
    const base = api.replace(/\/+$/, "");
    let stop = false;
    let timer: number | undefined;
    let failures = 0;
    let historyTried = false;
    const tick = async () => {
      try {
        const health = await getJson<ApiHealth>(`${base}/health`, { timeoutMs: TIMEOUT_MS });
        let fromApi: LivePrediction[] | null = null;
        if (!historyTried) {
          historyTried = true;
          fromApi = await loadHistory(base);
        }
        const pr = await request(`${base}/predict`, { timeoutMs: TIMEOUT_MS, allow: [503] });
        let pred: LivePrediction | null = null;
        let warming: string | null = null;
        if (pr.status === 503) {
          // the API's own "not ready yet" answer is JSON; a gateway's 503 page is not
          const body = await readJson<{ detail?: unknown }>(pr).catch(() => null);
          if (!body) throw new Error("/predict answered HTTP 503 without a JSON body (a proxy or gateway error?)");
          warming = String(body.detail ?? "warming up");
        } else {
          const body = await readJson<unknown>(pr);
          if (!isPrediction(body)) throw new Error("/predict answered something that is not a prediction");
          pred = body;
        }
        if (stop) return;
        failures = 0;
        setS((old) => {
          let history = old.history;
          let historyFrom = old.historyFrom;
          if (fromApi && fromApi.length) {
            history = mergeHistory(history, fromApi);
            historyFrom = "api";
          }
          if (pred && history[history.length - 1]?.window_start !== pred.window_start) history = mergeHistory(history, [pred]);
          return { health, history, historyFrom, warming, lastOk: Date.now(), error: null, failures: 0, nextRetryAt: null, blocked: null };
        });
      } catch (e) {
        if (stop) return;
        if (e instanceof HttpError && (e.kind === "signin" || e.kind === "forbidden")) {
          const kind = e.kind;
          setS((old) => ({ ...old, blocked: kind, error: e.message, nextRetryAt: null }));
          return; // no timer: wait for the user
        }
        failures += 1;
        const msg = (e as Error).message;
        const delay = Math.min(MAX_BACKOFF_MS, POLL_MS * 2 ** failures) * (0.8 + Math.random() * 0.4);
        setS((old) => ({ ...old, error: msg, failures, nextRetryAt: Date.now() + delay, blocked: null }));
        timer = window.setTimeout(tick, delay);
        return;
      }
      if (!stop) timer = window.setTimeout(tick, POLL_MS);
    };
    tick();
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
  }, [api, attempt]);

  const latest = s.history[s.history.length - 1] ?? null;
  let phase: FeedPhase;
  if (!api) phase = "idle";
  else if (s.blocked) phase = s.blocked;
  else if (s.failures > 0) phase = "disconnected";
  else if (s.lastOk === null) phase = "connecting";
  else if (s.warming) phase = "warming";
  else if (!s.health?.kafka_connected || s.health.pipeline_stalled || (s.health.seconds_since_last_window ?? 0) > STALE_AFTER_S) phase = "stale";
  else phase = "live";
  return { ...s, phase, latest, retry: () => setAttempt((a) => a + 1) };
}

/** GET /history; null when the API has none (older APIs: 404/405) or it failed for another reason. */
async function loadHistory(base: string): Promise<LivePrediction[] | null> {
  try {
    const r = await request(`${base}/history?limit=${KEEP_WINDOWS}`, { timeoutMs: TIMEOUT_MS, allow: [404, 405] });
    if (r.status === 404 || r.status === 405) return null;
    return parseHistory(await readJson<unknown>(r));
  } catch (e) {
    if (e instanceof HttpError && (e.kind === "signin" || e.kind === "forbidden")) throw e;
    console.warn("GET /history failed; the timeline starts empty:", e);
    return null;
  }
}

/** Plain-language reasons a browser may fail to reach the API, given the URL and the page. */
export function connectionHints(api: string): string[] {
  const shown = api.replace(/\/+$/, "") || "<api>";
  const hints: string[] = [];
  if (isLocalDemo()) hints.push("Start the stack with make up; the API listens on http://localhost:8000 and needs about 3 minutes of traffic before it can score.");
  hints.push(`Open ${shown}/health in a new tab: it should answer with JSON.`);
  const relative = api.startsWith("/");
  let host = "";
  if (!relative) {
    try {
      host = new URL(api).hostname;
    } catch {
      hints.unshift("The URL is not valid. It should look like https://traceguard.example.com/api or http://localhost:8000.");
    }
  }
  if (relative) {
    hints.push(`${shown} is a path on this site: the web gateway must forward it to the TraceGuard API.`);
  } else if (typeof location !== "undefined" && location.protocol === "https:" && api.startsWith("http://")) {
    hints.push(host === "localhost" || host === "127.0.0.1"
      ? "This page is served over https. Some browsers block requests from a public https page to localhost; if so, expose the API with an https tunnel (cloudflared tunnel --url http://localhost:8000) and use that URL."
      : "This page is served over https, so the browser blocks requests to an http:// API (mixed content). Use an https URL.");
  }
  if (!relative) hints.push("The API's TG_CORS_ORIGINS must include this page's origin.");
  return hints;
}
