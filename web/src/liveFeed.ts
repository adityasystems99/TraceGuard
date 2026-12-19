import { useEffect, useState } from "react";
import type { ApiHealth, LivePrediction } from "./types";

/** Connection phase of the live feed, as shown to the user. */
export type FeedPhase = "idle" | "connecting" | "live" | "warming" | "stale" | "disconnected";

export interface LiveFeed {
  phase: FeedPhase;
  health: ApiHealth | null;
  latest: LivePrediction | null;
  /** Predictions received since this page connected (the API keeps no history). */
  history: LivePrediction[];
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
const KEEP_WINDOWS = 360; // one hour of 10 s windows
/** No new telemetry window for this long = stale (3 windows of 10 s). */
export const STALE_AFTER_S = 30;

interface State {
  health: ApiHealth | null;
  history: LivePrediction[];
  warming: string | null;
  lastOk: number | null;
  error: string | null;
  failures: number;
  nextRetryAt: number | null;
}

const EMPTY: State = { health: null, history: [], warming: null, lastOk: null, error: null, failures: 0, nextRetryAt: null };

async function getWithTimeout(url: string): Promise<Response> {
  return fetch(url, { signal: AbortSignal.timeout(TIMEOUT_MS) });
}

/**
 * Poll GET /health and GET /predict. Every request has a timeout; after a failure the next
 * attempt waits with exponential backoff and jitter (3 s doubling to 30 s), so a dead URL is
 * not hammered. `retry()` tries again at once.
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
    const base = api.replace(/\/$/, "");
    let stop = false;
    let timer: number | undefined;
    let failures = 0;
    const tick = async () => {
      try {
        const hr = await getWithTimeout(`${base}/health`);
        if (!hr.ok) throw new Error(`/health answered HTTP ${hr.status}`);
        const health = (await hr.json()) as ApiHealth;
        const pr = await getWithTimeout(`${base}/predict`);
        let pred: LivePrediction | null = null;
        let warming: string | null = null;
        if (pr.status === 503) warming = String((await pr.json()).detail ?? "warming up");
        else if (!pr.ok) throw new Error(`/predict answered HTTP ${pr.status}`);
        else pred = (await pr.json()) as LivePrediction;
        if (stop) return;
        failures = 0;
        setS((old) => {
          let history = old.history;
          if (pred && history[history.length - 1]?.window_start !== pred.window_start)
            history = [...history.slice(-(KEEP_WINDOWS - 1)), pred];
          return { health, history, warming, lastOk: Date.now(), error: null, failures: 0, nextRetryAt: null };
        });
      } catch (e) {
        if (stop) return;
        failures += 1;
        const err = e as Error;
        const msg = err.name === "TimeoutError" ? `no answer within ${TIMEOUT_MS / 1000} s` : err.message;
        const delay = Math.min(MAX_BACKOFF_MS, POLL_MS * 2 ** failures) * (0.8 + Math.random() * 0.4);
        setS((old) => ({ ...old, error: msg, failures, nextRetryAt: Date.now() + delay }));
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
  else if (s.failures > 0) phase = "disconnected";
  else if (s.lastOk === null) phase = "connecting";
  else if (s.warming) phase = "warming";
  else if (!s.health?.kafka_connected || (s.health.seconds_since_last_window ?? 0) > STALE_AFTER_S) phase = "stale";
  else phase = "live";
  return { ...s, phase, latest, retry: () => setAttempt((a) => a + 1) };
}

/** Plain-language reasons a browser may fail to reach the API, given the URL and the page. */
export function connectionHints(api: string): string[] {
  const hints = [
    "Start the stack with make up; the API listens on http://localhost:8000 and needs about 3 minutes of traffic before it can score.",
    `Open ${api.replace(/\/$/, "") || "<api>"}/health in a new tab: it should answer with JSON.`,
  ];
  let host = "";
  try {
    host = new URL(api).hostname;
  } catch {
    hints.unshift("The URL is not valid. It should look like http://localhost:8000.");
  }
  if (typeof location !== "undefined" && location.protocol === "https:" && api.startsWith("http://")) {
    hints.push(host === "localhost" || host === "127.0.0.1"
      ? "This page is served over https. Some browsers block requests from a public https page to localhost; if so, expose the API with an https tunnel (cloudflared tunnel --url http://localhost:8000) and use that URL."
      : "This page is served over https, so the browser blocks requests to an http:// API (mixed content). Use an https URL, for example a cloudflared tunnel.");
  }
  hints.push("If the API runs behind TG_CORS_ORIGINS, that list must include this page's origin.");
  return hints;
}
