import { useMemo, useRef, useState, type ReactNode } from "react";
import type { ApiHealth, EvalFile, Incident, LivePrediction, Recorded } from "../types";
import { API_OVERRIDE_KEY, apiBase, getConfig, isLocalDemo, loginHref, normalizeBase, saveOverride } from "../config";
import { connectionHints, useLiveFeed, type LiveFeed } from "../liveFeed";
import {
  alertEvents, demoSession, fmtClock, fmtDateTime, riskStatus, signalLabel, sloLimits,
  windowSeconds, type AlertEvent, type DemoSession,
} from "../controlRoom";
import { RiskTimeline } from "./RiskTimeline";
import { Ago, AlertPanel, Indicators, RiskSummary, ServicePanel, StatusIcon } from "./ControlRoomPanels";

export type CrMode = "live" | "recorded";

const scrollTo = (id: string) => {
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  document.getElementById(id)?.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
};

/**
 * The opening page: is monitoring up, is risk rising, what to look at first.
 * Live = the TraceGuard API polled from this browser; Recorded = a `make demo` run whose
 * API outputs were saved (results/demo). Nothing here is simulated.
 */
export function ControlRoom({ recorded, recordedError, mode, onMode, onOpenIncident }: {
  recorded: Recorded | null;
  recordedError: string | null;
  mode: CrMode;
  onMode: (m: CrMode) => void;
  onOpenIncident: (id: string, mode: "recorded" | "live") => void;
}) {
  const [api, setApi] = useState(apiBase());
  const canEdit = getConfig().allowEndpointOverride;
  const [draft, setDraft] = useState(api);
  const urlInput = useRef<HTMLInputElement>(null);
  const feed = useLiveFeed(mode === "live" ? api : "");
  const runs = recorded?.demos.runs ?? [];
  const [runPick, setRunPick] = useState<number | null>(null);
  const runIndex = runPick ?? runs.length - 1;
  const demo: DemoSession | null = mode === "recorded" && runs[runIndex] ? demoSession(runs[runIndex]) : null;
  const history = mode === "live" ? feed.history : demo?.history ?? [];

  const connect = () => {
    const typed = normalizeBase(draft);
    saveOverride(API_OVERRIDE_KEY, typed);
    const url = typed || getConfig().apiBaseUrl; // an empty field goes back to the configured API
    setDraft(url);
    setApi(url);
    if (url === api) feed.retry();
  };
  const editUrl = () => {
    onMode("live");
    window.setTimeout(() => urlInput.current?.focus(), 0);
  };

  return (
    <div className="cr">
      <section className="cr-bar" aria-label="Data source and connection">
        <div className="cr-seg" role="group" aria-label="Data source">
          <button type="button" aria-pressed={mode === "live"} className={mode === "live" ? "on" : ""} onClick={() => onMode("live")}>Live</button>
          <button type="button" aria-pressed={mode === "recorded"} className={mode === "recorded" ? "on" : ""} onClick={() => onMode("recorded")}>Recorded</button>
        </div>
        {mode === "live" ? <LiveStatus feed={feed} api={api} /> : <RecordedStatus recorded={recorded} error={recordedError} demo={demo} />}
        <div className="cr-bar-right">
          {mode === "live" && !canEdit ? (
            <span className="endpoint">API <code>{api || "not configured"}</code></span>
          ) : mode === "live" ? (
            <form className="cr-url" onSubmit={(e) => { e.preventDefault(); connect(); }}>
              <label htmlFor="cr-api">API</label>
              <input id="cr-api" ref={urlInput} className="url" value={draft} placeholder="http://localhost:8000"
                onChange={(e) => setDraft(e.target.value)} spellCheck={false} />
              <button type="submit">{api && normalizeBase(draft) === api ? "Reconnect" : "Connect"}</button>
            </form>
          ) : runs.length > 0 && (
            <label className="cr-run">Run{" "}
              <select value={runIndex} onChange={(e) => setRunPick(Number(e.target.value))}>
                {runs.map((r, i) => {
                  const t = r.timeline[0]?.window_start;
                  const m = r.summary;
                  return <option key={i} value={i}>{t ? fmtDateTime(t) : `run ${i + 1}`} · {String(m.fault ?? "fault")} → {String(m.target ?? "?")}</option>;
                })}
              </select>
            </label>
          )}
        </div>
      </section>
      <Board key={`${mode}|${mode === "live" ? api : runIndex}`} mode={mode} history={history} feed={feed} api={api}
        demo={demo} recorded={recorded} recordedError={recordedError} onOpenIncident={onOpenIncident}
        onRecorded={() => onMode("recorded")} onEditUrl={canEdit ? editUrl : null} />
    </div>
  );
}

function LiveStatus({ feed, api }: { feed: LiveFeed; api: string }) {
  const h = feed.health;
  const last = feed.latest;
  let icon: "live" | "off" | "clock" = "live";
  let text: ReactNode;
  switch (feed.phase) {
    case "idle": icon = "off"; text = getConfig().allowEndpointOverride ? "Not connected: enter the API URL" : "Live mode is not configured for this deployment"; break;
    case "signin": icon = "off"; text = "Sign-in required: the API refused the request (HTTP 401)"; break;
    case "forbidden": icon = "off"; text = "Your role does not allow reading live predictions (HTTP 403)"; break;
    case "connecting": icon = "clock"; text = `Connecting to ${api}…`; break;
    case "disconnected":
      icon = "off";
      text = <>Disconnected: {feed.error}{feed.lastOk ? <> · last good update <Ago since={feed.lastOk} /></> : ""}</>;
      break;
    case "warming":
      icon = "clock";
      text = `Connected · warming up: ${h?.buffered_windows ?? "?"} of ${h?.lookback ?? "?"} windows buffered`;
      break;
    case "stale":
      icon = "clock";
      text = <>Connected, but telemetry is stale: {staleReason(h)}</>;
      break;
    case "live":
      text = <>Live · last window {last ? fmtClock(last.window_start) : "N/A"} · checked <Ago since={feed.lastOk!} /></>;
      break;
  }
  return (
    <div className={`cr-conn ${feed.phase}`} role="status" aria-live="polite">
      <StatusIcon kind={icon} />
      <span>{text}</span>
      {h?.mode === "fallback" && <span className="cr-conn-warn"><StatusIcon kind="warning" />model not loaded: fallback rule</span>}
    </div>
  );
}

function staleReason(h: ApiHealth | null): string {
  if (!h) return "no health data";
  if (h.pipeline_stalled) return "the pipeline is stalled: no spans are arriving, so scoring is paused";
  if (!h.kafka_connected) return `the API is not connected to Kafka${h.last_error ? ` (${h.last_error})` : ""}`;
  return `no new telemetry window for ${Math.round(h.seconds_since_last_window ?? 0)} s`;
}

function RecordedStatus({ recorded, error, demo }: { recorded: Recorded | null; error: string | null; demo: DemoSession | null }) {
  const prov = recorded?.demos.provenance;
  return (
    <div className="cr-conn recorded" role="status">
      <StatusIcon kind="recorded" />
      <span>
        {error ? `Recorded data could not be loaded: ${error}`
          : !recorded ? "Loading recorded data…"
            : !demo ? "This export has no recorded demo runs"
              : <>Recorded · not live · <code>make demo</code> run of {fmtDateTime(demo.history[0].window_start)}{prov ? ` · exported ${new Date(prov.exported_at).toLocaleString()}` : ""}</>}
      </span>
    </div>
  );
}

function Board({ mode, history, feed, api, demo, recorded, recordedError, onOpenIncident, onRecorded, onEditUrl }: {
  mode: CrMode; history: LivePrediction[]; feed: LiveFeed; api: string; demo: DemoSession | null;
  recorded: Recorded | null; recordedError: string | null;
  onOpenIncident: (id: string, mode: "recorded" | "live") => void; onRecorded: () => void; onEditUrl: (() => void) | null;
}) {
  const live = mode === "live";
  const sinceLabel = feed.historyFrom === "api" ? "in the API's recent history" : "since this page connected";
  const [pinned, setPinned] = useState<number | null>(null); // window_start; null = follow the latest
  const [selEvent, setSelEvent] = useState<string | null>(null);
  const [selService, setSelService] = useState<string | null>(null);
  const events = useMemo(() => alertEvents(history), [history]);
  const windowS = useMemo(() => windowSeconds(history), [history]);
  const pinnedIdx = pinned == null ? -1 : history.findIndex((p) => p.window_start === pinned);
  const index = pinnedIdx >= 0 ? pinnedIdx : history.length - 1;
  const p = history[index] as LivePrediction | undefined;
  const following = pinnedIdx < 0;
  const slo = sloLimits(recorded);
  const evaluation: EvalFile | null = recorded?.evaluation ?? null;
  const briefs = useMemo(() => new Map<string, Incident>((recorded?.incidents?.incidents ?? []).map((i) => [i.id, i])), [recorded]);
  const injected = demo?.fault && demo.target ? { fault: demo.fault, target: demo.target } : null;
  const fault = demo?.faultStart != null && demo.faultEnd != null && injected
    ? { label: `${injected.fault} → ${injected.target}`, start: demo.faultStart, end: demo.faultEnd } : null;

  const select = (i: number) => {
    const t = history[i]?.window_start;
    if (t == null) return;
    setPinned(live && i === history.length - 1 ? null : t);
  };
  const showEvent = (e: AlertEvent) => {
    setSelEvent(e.key);
    select(e.startIndex);
  };
  const inspect = (s: string) => {
    setSelService(s);
    scrollTo("cr-services");
  };
  const openEvent = (e: AlertEvent) => {
    showEvent(e);
    scrollTo("cr-alerts");
  };

  const when: ReactNode = !p ? null : live && following
    ? <>latest window {fmtClock(p.window_start)}</>
    : <>{live ? "viewing" : "recorded"} window {fmtClock(p.window_start)}{!live && index === history.length - 1 ? " (end of run)" : ""}</>;

  return (
    <>
      <div className="cr-top">
        <section className="card cr-hero" aria-labelledby="cr-risk-h">
          <h3 id="cr-risk-h">Current risk</h3>
          {p ? <RiskSummary p={p} when={when} evaluation={evaluation} slo={slo} /> : <NoData mode={mode} feed={feed} recorded={recorded} error={recordedError} />}
        </section>
        <section className="card cr-next" aria-labelledby="cr-next-h">
          <h3 id="cr-next-h">Next steps</h3>
          <NextSteps mode={mode} feed={feed} api={api} p={p ?? null} following={following} events={events} briefs={briefs}
            onInspect={inspect} onEvent={openEvent} onOpenIncident={(id) => onOpenIncident(id, live ? "live" : "recorded")}
            onRecorded={onRecorded} onEditUrl={onEditUrl} hasRecorded={!!recorded?.demos.runs.length} />
        </section>
      </div>

      <section aria-label="Frontend indicators"><Indicators history={history} index={index} slo={slo} /></section>

      <section className="card" aria-labelledby="cr-tl-h">
        <div className="cr-card-head">
          <h3 id="cr-tl-h">Risk timeline {live
            ? <small>{feed.historyFrom === "api" ? "recent windows from the API's history, then live" : `since this page connected${feed.lastOk ? " (this API has no /history)" : ""}`}</small>
            : <small>whole recorded run</small>}</h3>
          {history.length > 1 && (
            <div className="cr-stepper">
              <button type="button" aria-label="Previous window" disabled={index <= 0} onClick={() => select(index - 1)}>‹</button>
              <span>{p ? fmtClock(p.window_start) : "N/A"}</span>
              <button type="button" aria-label="Next window" disabled={index >= history.length - 1} onClick={() => select(index + 1)}>›</button>
              <button type="button" disabled={following || index === history.length - 1} onClick={() => setPinned(null)}>{live ? "Follow live" : "End of run"}</button>
            </div>
          )}
        </div>
        <RiskTimeline history={history} events={events} windowS={windowS} selectedIndex={index} selectedEvent={selEvent}
          fault={fault} onSelectIndex={select} onSelectEvent={(k) => { const e = events.find((x) => x.key === k); if (e) openEvent(e); }} />
      </section>

      <div className="cr-bottom">
        <section className="card" id="cr-services" aria-labelledby="cr-svc-h">
          <h3 id="cr-svc-h">Highest-risk services <small>at {p ? fmtClock(p.window_start) : "N/A"}</small></h3>
          <ServicePanel history={history} index={index} meta={recorded?.meta ?? null} injectedTarget={injected?.target ?? null}
            selected={selService} onSelect={setSelService} />
        </section>
        <section className="card" id="cr-alerts" aria-labelledby="cr-al-h">
          <h3 id="cr-al-h">Alerts and incidents <small>{live ? sinceLabel : "in this run"}</small></h3>
          {events.length ? (
            <AlertPanel events={events} selected={selEvent} onSelect={(k) => { const e = events.find((x) => x.key === k); if (e) showEvent(e); else setSelEvent(null); }}
              onShow={showEvent} briefs={briefs} live={live} injected={injected}
              onOpenIncident={(id) => onOpenIncident(id, live ? "live" : "recorded")} />
          ) : (
            <p className="muted">{history.length ? `No alerts ${live ? sinceLabel : "in this run"}.` : "No windows yet."}</p>
          )}
          <p className="note">An alert “preceded” a breach only if an SLO incident (2+ breaching windows in a row, the dataset's definition) began after it opened and within the {history[0]?.horizon_s ?? 60} s horizon after it closed.</p>
        </section>
      </div>
    </>
  );
}

function NoData({ mode, feed, recorded, error }: { mode: CrMode; feed: LiveFeed; recorded: Recorded | null; error: string | null }) {
  if (mode === "recorded") {
    return <p className="muted">{error ? `Recorded data could not be loaded (${error}).` : !recorded ? "Loading recorded data…" : "No recorded demo runs in this export, so there is nothing to show. Run make demo, then the exporter."}</p>;
  }
  const msg: Record<LiveFeed["phase"], string> = {
    idle: "No API connected, so risk is unknown.",
    signin: "Risk is unknown: sign in to see live predictions.",
    forbidden: "Risk is unknown: your role cannot read live predictions.",
    connecting: "Connecting…",
    disconnected: "Risk is unknown: the API cannot be reached.",
    warming: `Risk is not scored yet: the API is collecting its first ${feed.health?.lookback ?? 18} windows of traffic (${feed.health?.buffered_windows ?? 0} so far).`,
    stale: "No scored window received yet, and telemetry is stale.",
    live: "Waiting for the first scored window…",
  };
  return (
    <div className="cr-status unknown">
      <StatusIcon kind={feed.phase === "warming" || feed.phase === "connecting" ? "clock" : "off"} />
      <span>{msg[feed.phase]}</span>
    </div>
  );
}

interface Step { tone: "critical" | "warning" | "good" | "info"; title: string; body?: ReactNode; actions?: { label: string; run: () => void }[] }

function NextSteps({ mode, feed, api, p, following, events, briefs, onInspect, onEvent, onOpenIncident, onRecorded, onEditUrl, hasRecorded }: {
  mode: CrMode; feed: LiveFeed; api: string; p: LivePrediction | null; following: boolean; events: AlertEvent[];
  briefs: Map<string, Incident>; onInspect: (s: string) => void; onEvent: (e: AlertEvent) => void;
  onOpenIncident: (id: string) => void; onRecorded: () => void; onEditUrl: (() => void) | null; hasRecorded: boolean;
}) {
  const live = mode === "live";
  const steps: Step[] = [];
  const recordedAction = hasRecorded ? [{ label: "View a recorded run", run: onRecorded }] : [];
  if (live && feed.phase === "idle") {
    steps.push(onEditUrl
      ? { tone: "info", title: "Connect to a TraceGuard API",
        body: isLocalDemo()
          ? <>Enter the API URL above (for a local stack: <code>http://localhost:8000</code>, after <code>make up</code>).</>
          : <>Enter the API URL above.</>,
        actions: [{ label: "Enter the URL", run: onEditUrl }, ...recordedAction] }
      : { tone: "info", title: "Live mode is not configured",
        body: "This deployment has no TraceGuard API configured (apiBaseUrl in config.json), so only recorded runs can be shown.",
        actions: recordedAction });
  } else if (live && feed.phase === "signin") {
    const login = loginHref();
    steps.push({ tone: "warning", title: "Sign in to see live predictions",
      body: login
        ? <>The API answered 401: your session is missing or has expired. <a href={login}>Sign in</a>, then press Retry.</>
        : <>The API answered 401, but this dashboard has no auth proxy configured (config.json auth.mode is “none”), so it cannot sign you in. Ask the operator.</>,
      actions: [{ label: "Retry", run: feed.retry }, ...recordedAction] });
  } else if (live && feed.phase === "forbidden") {
    steps.push({ tone: "warning", title: "Your role does not allow this",
      body: "The API answered 403: you are signed in, but your account lacks the viewer role. Ask an administrator for access.",
      actions: [{ label: "Retry", run: feed.retry }, ...recordedAction] });
  } else if (live && feed.phase === "disconnected") {
    steps.push({ tone: "critical", title: `Cannot reach ${api}`,
      body: (<><p className="cr-sub">{feed.error}{feed.nextRetryAt ? " · retrying automatically with backoff" : ""}</p>
        <ol className="cr-hints">{connectionHints(api).map((h) => <li key={h}>{h}</li>)}</ol></>),
      actions: [{ label: "Retry now", run: feed.retry }, ...(onEditUrl ? [{ label: "Change the URL", run: onEditUrl }] : []), ...recordedAction] });
  } else if (live && feed.phase === "warming") {
    steps.push({ tone: "info", title: "Wait for the model to warm up",
      body: `The API needs ${feed.health?.lookback ?? 18} windows (10 s each) of traffic before its first prediction; ${feed.health?.buffered_windows ?? 0} are buffered. Nothing to investigate yet.` });
  } else if (live && feed.phase === "stale") {
    steps.push({ tone: "warning", title: "Telemetry is not arriving",
      body: <>{staleReason(feed.health)}. Predictions below are from the last window that arrived. {isLocalDemo()
        ? <>Check that the collector and Kafka containers are running (<code>docker ps</code>) and the shop is receiving traffic.</>
        : <>Check the collector, Kafka and the predictor (see the runbooks).</>}</> });
  }

  if (p) {
    const status = riskStatus(p);
    const top = p.suspects?.[0]?.service ?? p.top_signals?.[0]?.service ?? null;
    const open = events.find((e) => e.open) ?? null;
    const ev = p.incident_id ? events.find((e) => e.incidentId === p.incident_id) ?? open : null;
    const prefix = live && following ? "" : `At ${fmtClock(p.window_start)}: `;
    if (status !== "normal") {
      const actions: Step["actions"] = [];
      if (top) actions.push({ label: `Inspect ${top}`, run: () => onInspect(top) });
      if (ev) actions.push({ label: "Alert details", run: () => onEvent(ev) });
      if (ev?.incidentId && (live || briefs.has(ev.incidentId))) actions.push({ label: live ? "Open in Incidents" : "Open the incident brief", run: () => onOpenIncident(ev.incidentId!) });
      const sig = p.top_signals?.find((s) => s.service === top);
      steps.push({
        tone: status === "breached" ? "critical" : "warning",
        title: status === "breached"
          ? `${prefix}the SLO is breached${top ? `: start with ${top}` : ""}`
          : `${prefix}risk is above the alert threshold${top ? `: look at ${top} first` : ""}`,
        body: (<>
          {top && <p className="cr-sub">{top} is the top suspect{sig ? ` (${signalLabel(sig.signal)}, z ${sig.z.toFixed(1)})` : ""}. Suspects are a statistical ranking, not a confirmed cause.</p>}
          {p.alert && p.mitigation && (
            <p className="cr-advice"><span className="cr-advice-tag">Advisory</span> {p.mitigation.suggestion} <span className="cr-sub">Suggestion only: never executed automatically. Scale and rollback need a person's approval on the Incidents tab.</span></p>
          )}
        </>),
        actions,
      });
    } else if (live && (feed.phase === "live" || feed.phase === "stale")) {
      const last = [...events].reverse()[0];
      steps.push({ tone: "good", title: "No alert: monitoring is active",
        body: <>Last window scored at {fmtClock(p.window_start)} (checked {feed.lastOk ? <Ago since={feed.lastOk} /> : "N/A"}). {last ? `The last alert (${last.incidentId ?? fmtClock(last.start)}) ${last.open ? "is still open while the alert policy confirms recovery" : `closed at ${fmtClock(last.until)}`}.` : feed.historyFrom === "api" ? "No alert in the API's recent history." : "No alert since this page connected."}</>,
        actions: last ? [{ label: "Review the last alert", run: () => onEvent(last) }] : undefined });
    } else if (!live) {
      steps.push({ tone: "good", title: `${prefix}no alert in this window`,
        body: events.length ? "Select an alert on the timeline or in the list to see what happened before it." : "This run had no alerts." ,
        actions: events.length ? [{ label: "Review the run's alert", run: () => onEvent(events[events.length - 1]) }] : undefined });
    }
  }
  if (!live) {
    steps.push({ tone: "info", title: "This is a recorded run, not live monitoring",
      body: "Nothing is being watched right now. Switch to Live to monitor the running system." });
  }
  if (!steps.length) steps.push({ tone: "info", title: "Waiting for data" });

  const icon = { critical: "critical", warning: "warning", good: "good", info: "recorded" } as const;
  return (
    <ol className="cr-steps">
      {steps.map((s, i) => (
        <li key={i} className={s.tone}>
          <div className="cr-step-title"><StatusIcon kind={icon[s.tone]} /><strong>{s.title}</strong></div>
          {s.body && <div className="cr-step-body">{s.body}</div>}
          {s.actions && s.actions.length > 0 && (
            <div className="cr-actions">{s.actions.map((a) => <button type="button" key={a.label} onClick={a.run}>{a.label}</button>)}</div>
          )}
        </li>
      ))}
    </ol>
  );
}

