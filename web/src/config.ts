/**
 * Runtime configuration.
 *
 * At startup the app reads `/config.json` from its own origin (no cache). One image can then run
 * in every environment: the deployment writes config.json, nothing is baked into the bundle.
 * Without the file (Vercel, a plain static host, `npm run dev`) the build-time VITE_API_URL /
 * VITE_AGENT_URL are used, then the localhost defaults, but only in `npm run dev`. A production
 * build without any config has no live endpoint and opens in Recorded mode.
 */

export type Environment = "dev" | "staging" | "prod" | "demo";
export type AuthMode = "none" | "proxy";

export interface RuntimeConfig {
  environment: Environment;
  /** "" = no live API configured. "/api" (same origin) or an absolute URL. No trailing slash. */
  apiBaseUrl: string;
  agentBaseUrl: string;
  auth: { mode: AuthMode; loginUrl: string; logoutUrl: string };
  credentials: RequestCredentials;
  /** Whether URLs typed in the UI (saved in localStorage) may replace the configured ones. */
  allowEndpointOverride: boolean;
  /** Where the values came from, shown in the UI. */
  source: "config.json" | "build" | "dev-defaults" | "none";
  /** Set when config.json exists but could not be used (the fallback is then in effect). */
  problem: string | null;
}

const ENVIRONMENTS: readonly Environment[] = ["dev", "staging", "prod", "demo"];
const CREDENTIALS: readonly RequestCredentials[] = ["same-origin", "include", "omit"];
const DEV_API = "http://localhost:8000";
const DEV_AGENT = "http://localhost:8001";
const CONFIG_TIMEOUT_MS = 4000;

/** Keys of the URL overrides typed in the UI. */
export const API_OVERRIDE_KEY = "tg_api_url";
export const AGENT_OVERRIDE_KEY = "tg_agent_url";

/** Trim and drop trailing slashes, so `${base}/health` never has a double slash. */
export function normalizeBase(url: string | undefined | null): string {
  return (url ?? "").trim().replace(/\/+$/, "");
}

function isEndpoint(v: unknown): v is string {
  if (typeof v !== "string") return false;
  const s = v.trim();
  return s === "" || s.startsWith("/") || /^https?:\/\/[^\s]+$/i.test(s);
}

function isPath(v: unknown): v is string {
  return typeof v === "string" && (v.startsWith("/") || /^https?:\/\//i.test(v));
}

/** The configuration used when there is no config.json. */
export function fallbackConfig(isDev: boolean, env: { VITE_API_URL?: string; VITE_AGENT_URL?: string }): RuntimeConfig {
  const buildApi = normalizeBase(env.VITE_API_URL);
  const buildAgent = normalizeBase(env.VITE_AGENT_URL);
  const api = buildApi || (isDev ? DEV_API : "");
  const agent = buildAgent || (isDev ? DEV_AGENT : "");
  return {
    environment: isDev ? "dev" : "demo",
    apiBaseUrl: api,
    agentBaseUrl: agent,
    auth: { mode: "none", loginUrl: "/oauth2/start", logoutUrl: "/oauth2/sign_out" },
    credentials: "same-origin",
    allowEndpointOverride: true,
    source: buildApi || buildAgent ? "build" : isDev ? "dev-defaults" : "none",
    problem: null,
  };
}

/**
 * Validate a parsed config.json. Throws an Error naming the bad field; missing optional fields
 * get safe defaults (no endpoint, auth none, same-origin credentials, overrides only in dev/demo).
 */
export function parseConfig(raw: unknown): RuntimeConfig {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) throw new Error("config.json must be a JSON object");
  const o = raw as Record<string, unknown>;
  const environment = o.environment ?? "prod";
  if (!ENVIRONMENTS.includes(environment as Environment)) throw new Error(`environment must be one of ${ENVIRONMENTS.join(", ")}`);
  for (const k of ["apiBaseUrl", "agentBaseUrl"] as const) {
    if (o[k] !== undefined && !isEndpoint(o[k])) throw new Error(`${k} must be "", a path starting with / or an http(s) URL`);
  }
  const auth = (o.auth ?? {}) as Record<string, unknown>;
  if (typeof auth !== "object" || Array.isArray(auth)) throw new Error("auth must be an object");
  const mode = auth.mode ?? "none";
  if (mode !== "none" && mode !== "proxy") throw new Error('auth.mode must be "none" or "proxy"');
  for (const k of ["loginUrl", "logoutUrl"] as const) {
    if (auth[k] !== undefined && !isPath(auth[k])) throw new Error(`auth.${k} must be a path or an http(s) URL`);
  }
  const credentials = o.credentials ?? "same-origin";
  if (!CREDENTIALS.includes(credentials as RequestCredentials)) throw new Error(`credentials must be one of ${CREDENTIALS.join(", ")}`);
  if (o.allowEndpointOverride !== undefined && typeof o.allowEndpointOverride !== "boolean") throw new Error("allowEndpointOverride must be true or false");
  const env = environment as Environment;
  return {
    environment: env,
    apiBaseUrl: normalizeBase(o.apiBaseUrl as string | undefined),
    agentBaseUrl: normalizeBase(o.agentBaseUrl as string | undefined),
    auth: {
      mode: mode as AuthMode,
      loginUrl: (auth.loginUrl as string | undefined) ?? "/oauth2/start",
      logoutUrl: (auth.logoutUrl as string | undefined) ?? "/oauth2/sign_out",
    },
    credentials: credentials as RequestCredentials,
    allowEndpointOverride: (o.allowEndpointOverride as boolean | undefined) ?? (env === "dev" || env === "demo"),
    source: "config.json",
    problem: null,
  };
}

/** Fetch and validate /config.json; fall back to the build-time configuration. Never throws. */
export async function loadRuntimeConfig(): Promise<RuntimeConfig> {
  const fallback = fallbackConfig(import.meta.env.DEV, import.meta.env);
  let r: Response;
  try {
    r = await fetch(`${import.meta.env.BASE_URL}config.json`, {
      cache: "no-store", credentials: "same-origin", signal: AbortSignal.timeout(CONFIG_TIMEOUT_MS),
    });
  } catch {
    return fallback; // offline or blocked: behave as if there were no file
  }
  // A missing file is normal (404). Static hosts with an SPA fallback answer with index.html instead.
  const type = r.headers.get("content-type") ?? "";
  if (!r.ok || !type.includes("json")) return fallback;
  try {
    return parseConfig(await r.json());
  } catch (e) {
    console.error("config.json ignored:", e);
    return { ...fallback, problem: `config.json was ignored: ${(e as Error).message}` };
  }
}

let current: RuntimeConfig = fallbackConfig(import.meta.env.DEV, import.meta.env);

export function setConfig(c: RuntimeConfig): void {
  current = c;
}

export function getConfig(): RuntimeConfig {
  return current;
}

function override(key: string): string {
  if (!current.allowEndpointOverride) return "";
  try {
    return normalizeBase(localStorage.getItem(key));
  } catch {
    return "";
  }
}

/** The API base in effect: a URL typed in the UI (when allowed), else the configured one. */
export function apiBase(): string {
  return override(API_OVERRIDE_KEY) || current.apiBaseUrl;
}

export function agentBase(): string {
  return override(AGENT_OVERRIDE_KEY) || current.agentBaseUrl;
}

/** Save a URL typed in the UI. Ignored when overrides are not allowed. */
export function saveOverride(key: string, url: string): void {
  if (!current.allowEndpointOverride) return;
  try {
    const v = normalizeBase(url);
    if (v) localStorage.setItem(key, v);
    else localStorage.removeItem(key);
  } catch {
    // storage disabled: the URL just is not remembered
  }
}

/** Where to send a person to sign in (auth proxy), coming back to this page afterwards. */
export function loginHref(): string | null {
  if (current.auth.mode !== "proxy") return null;
  const url = current.auth.loginUrl;
  const back = encodeURIComponent(location.pathname + location.search + location.hash);
  return `${url}${url.includes("?") ? "&" : "?"}rd=${back}`;
}

/** Copy for the local demo (make up, localhost) only makes sense in dev and demo builds. */
export function isLocalDemo(): boolean {
  return current.environment === "dev" || current.environment === "demo";
}
