/**
 * One fetch wrapper for every call the dashboard makes: configured credentials mode, an
 * X-Request-ID header (so a failure can be found in the server's JSON logs), a timeout, and
 * errors sorted into kinds the UI can explain (sign-in needed, role too low, unreachable...).
 */
import { useSyncExternalStore } from "react";
import { getConfig } from "./config";

export type ErrorKind = "signin" | "forbidden" | "http" | "network" | "timeout" | "format";

export class HttpError extends Error {
  readonly kind: ErrorKind;
  readonly status: number | null;
  readonly requestId: string;
  constructor(kind: ErrorKind, message: string, status: number | null, requestId: string) {
    super(message);
    this.name = "HttpError";
    this.kind = kind;
    this.status = status;
    this.requestId = requestId;
  }
}

/** 32 hex characters. crypto.getRandomValues also works on plain http (randomUUID does not). */
export function newRequestId(): string {
  const b = new Uint8Array(16);
  crypto.getRandomValues(b);
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}

// ---- sign-in state shared by all views (a 401 anywhere shows one banner, not a retry storm)
let signinNeeded = false;
const listeners = new Set<() => void>();
function setSignin(v: boolean) {
  if (signinNeeded === v) return;
  signinNeeded = v;
  listeners.forEach((l) => l());
}
export function clearSigninNeeded(): void {
  setSignin(false);
}
export function useSigninNeeded(): boolean {
  return useSyncExternalStore(
    (l) => { listeners.add(l); return () => { listeners.delete(l); }; },
    () => signinNeeded,
  );
}

const DEFAULT_TIMEOUT_MS = 8000;

export interface RequestOptions {
  method?: "GET" | "POST";
  /** JSON body; sets Content-Type. */
  json?: unknown;
  timeoutMs?: number;
  /** Statuses returned to the caller instead of thrown (e.g. 503 warming, 404 on older APIs). */
  allow?: number[];
  /** false for static files: their success says nothing about the API session. Default true. */
  trackSignin?: boolean;
}

async function detailOf(r: Response): Promise<string> {
  try {
    const text = await r.text();
    try {
      const body = JSON.parse(text) as { detail?: unknown };
      if (typeof body.detail === "string") return body.detail;
      if (body.detail !== undefined) return JSON.stringify(body.detail).slice(0, 200);
    } catch {
      // not JSON
    }
    return (r.headers.get("content-type") ?? "").includes("html") ? "" : text.slice(0, 200);
  } catch {
    return "";
  }
}

/** fetch with the dashboard's rules. Resolves only for ok (or allowed) responses. */
export async function request(url: string, opts: RequestOptions = {}): Promise<Response> {
  const cfg = getConfig();
  const requestId = newRequestId();
  const headers: Record<string, string> = { "X-Request-ID": requestId, Accept: "application/json, text/plain;q=0.9" };
  if (opts.json !== undefined) headers["Content-Type"] = "application/json";
  const timeoutMs = opts.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  let r: Response;
  try {
    r = await fetch(url, {
      method: opts.method ?? "GET",
      headers,
      body: opts.json === undefined ? undefined : JSON.stringify(opts.json),
      credentials: cfg.credentials,
      cache: "no-store",
      // behind an auth proxy an expired session answers with a redirect to the login page:
      // do not follow it into a CORS error, report "sign in required" instead
      redirect: cfg.auth.mode === "proxy" ? "manual" : "follow",
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (e) {
    const err = e as Error;
    if (err.name === "TimeoutError") throw new HttpError("timeout", `no answer within ${timeoutMs / 1000} s`, null, requestId);
    throw new HttpError("network", `network error (${err.message || "unreachable"}); the server may be down or block this origin (CORS)`, null, requestId);
  }
  const track = opts.trackSignin ?? true;
  if (r.type === "opaqueredirect" || r.status === 401) {
    if (track) setSignin(true);
    throw new HttpError("signin", "sign-in required", 401, requestId);
  }
  if (opts.allow?.includes(r.status)) return r;
  if (r.status === 403) throw new HttpError("forbidden", "your role does not allow this", 403, requestId);
  if (!r.ok) {
    const detail = await detailOf(r);
    throw new HttpError("http", `HTTP ${r.status}${detail ? `: ${detail}` : ""}`, r.status, requestId);
  }
  if (track) setSignin(false);
  return r;
}

/** Parse a JSON body; an HTML page instead of JSON (often a login page) becomes a clear error. */
export async function readJson<T>(r: Response): Promise<T> {
  const text = await r.text();
  try {
    return JSON.parse(text) as T;
  } catch {
    const html = /^\s*</.test(text);
    throw new HttpError("format", html
      ? "expected JSON but got an HTML page (a sign-in page or the wrong URL?)"
      : "the answer is not valid JSON", r.status, "");
  }
}

export async function getJson<T>(url: string, opts: RequestOptions = {}): Promise<T> {
  return readJson<T>(await request(url, opts));
}

/** A one-line message for the UI, with the request id so it can be found in the server logs. */
export function describeError(e: unknown): string {
  if (e instanceof HttpError) {
    const base = e.kind === "signin" ? "Sign-in required"
      : e.kind === "forbidden" ? "Your role does not allow this"
        : e.message;
    // only an answered request can be found in the server logs
    return e.requestId && e.status !== null && e.kind !== "signin" ? `${base} (request ${e.requestId})` : base;
  }
  return e instanceof Error ? e.message : String(e);
}

export function isAuthError(e: unknown): e is HttpError {
  return e instanceof HttpError && (e.kind === "signin" || e.kind === "forbidden");
}
