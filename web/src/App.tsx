import { useEffect, useState } from "react";
import { loadRecorded } from "./data";
import { apiBase, getConfig, loginHref } from "./config";
import { clearSigninNeeded, useSigninNeeded } from "./http";
import type { IncidentFocus, Recorded } from "./types";
import { MODEL_LABELS } from "./theme";
import { Card, Markdown, StatTile } from "./components/common";
import { fmtStat } from "./format";
import { TimelineView } from "./components/TimelineView";
import { RiskView } from "./components/RiskView";
import { ModelsView } from "./components/ModelsView";
import { LiveView } from "./components/LiveView";
import { ArchitectureView } from "./components/ArchitectureView";
import { IncidentsView } from "./components/IncidentsView";
import { RefundView } from "./components/RefundView";
import { ResultsView } from "./components/ResultsView";
import { ControlRoom, type CrMode } from "./components/ControlRoom";
import { RiverBackdrop } from "./components/RiverBackdrop";

const TABS = ["Control room", "Overview", "Fault timeline", "Service risk", "Models", "Results", "Live", "Incidents", "Refund queue", "Architecture", "Interview notes"] as const;
type Tab = (typeof TABS)[number];

function Overview({ data }: { data: Recorded }) {
  const d = data.meta.dataset;
  const s = data.results.summary;
  const best = Object.keys(s).reduce((a, b) =>
    ((s[b].test?.pr_auc as { mean: number } | undefined)?.mean ?? -1) >
    ((s[a].test?.pr_auc as { mean: number } | undefined)?.mean ?? -1) ? b : a);
  const tr = s.transformer;
  return (
    <>
      <Card>
        <p className="lead">
          TraceGuard watches distributed traces from a 10-service shop running on Kubernetes and predicts
          whether the user-facing SLO will break in the next {d.horizon_s} s, so an on-call engineer gets a
          warning <em>before</em> users feel it. Faults (network delay and loss, CPU and memory stress, pod
          crashes) are injected on purpose, and every number on this page comes from that recorded run.
        </p>
      </Card>
      <div className="tiles">
        <StatTile label="recorded traffic" value={`${d.hours.toFixed(1)} h`} sub={`${d.windows.toLocaleString()} windows of 10 s`} />
        <StatTile label="fault episodes" value={String(d.episodes)} sub={`${d.incidents} SLO incidents`} />
        <StatTile label={`best test AUPRC (${MODEL_LABELS[best]})`} value={fmtStat(s[best].test?.pr_auc, "num", 2)} sub="seen fault types" />
        {tr && <StatTile label="Transformer AUPRC, unseen fault types" value={fmtStat(tr.test_unseen?.pr_auc, "num", 2)} sub={`incidents warned: ${fmtStat(tr.test_unseen?.incident_recall, "pct")}`} />}
      </div>
      <Card title="Per-fault summary" note="Time-to-breach = median seconds from fault start to the first SLO breach, for episodes that caused one.">
        <table>
          <thead><tr><th>fault type</th><th>role</th><th>episodes</th><th>caused an incident</th><th>median time-to-breach</th></tr></thead>
          <tbody>
            {d.per_fault.map((f) => (
              <tr key={f.fault}>
                <td>{f.fault}</td>
                <td>{data.meta.collection.unseen.includes(f.fault) ? "unseen (test only)" : "seen"}</td>
                <td>{f.episodes}</td>
                <td>{f.with_incident}</td>
                <td>{f.median_s_to_first_breach != null ? `${f.median_s_to_first_breach.toFixed(0)} s` : "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <Card title="Splits" note="Time-based splits with a gap between them so no window's history leaks across. Unseen fault types appear only in the last part of the run and are never used for training or threshold tuning.">
        <table>
          <thead><tr><th>split</th><th>samples</th><th>positives</th><th>positive rate</th><th>hours</th></tr></thead>
          <tbody>
            {Object.entries(d.splits).map(([k, v]) => (
              <tr key={k}><td>{k}</td><td>{v.samples}</td><td>{v.positives}</td><td>{v.positive_rate != null ? `${(v.positive_rate * 100).toFixed(1)}%` : "–"}</td><td>{v.hours_span.toFixed(2)}</td></tr>
            ))}
          </tbody>
        </table>
      </Card>
      {data.demos.runs.length > 0 && (
        <Card title="Live demo runs (make demo)" note="A ramping fault injected into the running system while the deployed model scored live traffic. Incident = 2+ consecutive breaching windows, as in the dataset. Sustained = the alert stayed on without a gap until the incident; confident = probability of at least 50%.">
          <table>
            <thead><tr><th>fault → target</th><th>first SLO incident</th><th>sustained alert lead</th><th>confident alert lead</th></tr></thead>
            <tbody>
              {data.demos.runs.map((r, i) => {
                const m = r.summary as Record<string, number | string | null>;
                const lead = (k: string) => (typeof m[k] === "number" ? `${m[k]} s before` : "none");
                return (
                  <tr key={i}>
                    <td>{String(m.fault)} → {String(m.target)}</td>
                    <td>{typeof m.first_breach_window === "number" ? new Date(m.first_breach_window * 1000).toLocaleString() : "no breach"}</td>
                    <td>{lead("sustained_alert_lead_s")}</td>
                    <td>{lead("confident_alert_lead_s")}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </Card>
      )}
      {(
        <Card title="Honest caveats">
          <ul>
            <li>Small test set: 4 SLO incidents in the seen-fault test period and 8 in the unseen one, so per-incident percentages move in big steps.</li>
            <li>Fault types never seen in training (packet loss, memory pressure) are mostly missed by every model.</li>
            <li>Mitigations shown in the live view are suggestions for a human, not automatic actions, and were not tested to prevent failures.</li>
            <li>One cluster, one app, one load pattern: results may not transfer to other systems without retraining.</li>
          </ul>
        </Card>
      )}
    </>
  );
}

/** Sign-in needed (a 401 from the API or agent) and config problems, shown above every tab. */
function Banners() {
  const signin = useSigninNeeded();
  const cfg = getConfig();
  const login = loginHref();
  return (
    <>
      {cfg.problem && <div className="banner warn" role="alert">{cfg.problem}. Using the built-in defaults instead.</div>}
      {signin && (
        <div className="banner" role="alert">
          <strong>Sign in required.</strong>{" "}
          {login
            ? <>Your session has expired or you are not signed in. <a href={login}>Sign in</a>, then come back.</>
            : <>The server asked for a sign-in, but this dashboard is not set up with an auth proxy (config.json auth.mode is “none”). Ask the operator.</>}
          {" "}<button type="button" onClick={clearSigninNeeded}>Dismiss</button>
        </div>
      )}
    </>
  );
}

export default function App() {
  const [data, setData] = useState<Recorded | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>(() => (TABS as readonly string[]).includes(location.hash.slice(1).replace(/-/g, " ")) ? (location.hash.slice(1).replace(/-/g, " ") as Tab) : "Control room");
  // control-room data source: Live when an API URL is configured, else Recorded (remembered).
  // Without any API URL (a production build with no config.json) Live is unavailable.
  const [crMode, setCrMode] = useState<CrMode>(() => {
    const saved = localStorage.getItem("tg_cr_mode");
    if (saved === "recorded") return "recorded";
    return apiBase() ? "live" : "recorded";
  });
  const [focus, setFocus] = useState<IncidentFocus | null>(null);

  useEffect(() => {
    loadRecorded().then(setData).catch((e) => setErr(String(e)));
  }, []);
  useEffect(() => {
    history.replaceState(null, "", `#${tab.replace(/ /g, "-")}`);
    // the control room is the dark "operations" view; the other tabs keep the light report style
    document.documentElement.dataset.theme = tab === "Control room" ? "dark" : "light";
  }, [tab]);

  const chooseMode = (m: CrMode) => {
    setCrMode(m);
    localStorage.setItem("tg_cr_mode", m);
  };
  const openIncident = (id: string, mode: "recorded" | "live") => {
    setFocus({ id, mode, nonce: Date.now() });
    setTab("Incidents");
    window.scrollTo(0, 0);
  };

  const prov = data?.results.provenance;
  const isShort = prov?.run === "short";
  const control = tab === "Control room";
  // tabs that need the recorded files; Control room, Live and Incidents also work without them
  const recordedTab = !control && tab !== "Live" && tab !== "Incidents";
  const cfg = getConfig();
  return (
    <div className="app">
      {control && <RiverBackdrop />}
      <header>
        <div>
          <h1>TraceGuard</h1>
          <p className="subtitle">Predicting microservice failures from distributed traces, before users notice · <a className="intro-link" href="/opening/">Intro reel</a></p>
        </div>
        {control && (crMode === "live"
          ? <div className="badge live">LIVE MODE<small>polling the TraceGuard API</small></div>
          : <div className="badge" title="source: results/demo/*.json">RECORDED RUN · make demo<small>saved API outputs, not live</small></div>)}
        {prov && !control && tab !== "Live" && (
          <div className={`badge ${isShort ? "warn" : ""}`} title={`source: ${prov.source}`}>
            RECORDED RUN · {prov.run}
            {isShort ? " (smoke test, not final results)" : ""}
            <small>exported {new Date(prov.exported_at).toLocaleString()}</small>
          </div>
        )}
        {tab === "Live" && <div className="badge live">LIVE MODE</div>}
        {cfg.auth.mode === "proxy" && <a className="signout" href={cfg.auth.logoutUrl}>Sign out</a>}
      </header>
      <Banners />
      <nav>
        {TABS.map((t) => (
          <button key={t} className={t === tab ? "tab active" : "tab"} onClick={() => setTab(t)}>{t}</button>
        ))}
      </nav>
      <main>
        {err && recordedTab && <Card title="Could not load recorded data"><p>{err}</p></Card>}
        {!data && !err && recordedTab && <p className="muted">Loading recorded run…</p>}
        {control && <ControlRoom recorded={data} recordedError={err} mode={crMode} onMode={chooseMode} onOpenIncident={openIncident} />}
        {data && tab === "Overview" && <Overview data={data} />}
        {data && tab === "Fault timeline" && <TimelineView data={data} />}
        {data && tab === "Service risk" && <RiskView data={data} />}
        {data && tab === "Models" && <ModelsView data={data} />}
        {data && tab === "Results" && <ResultsView data={data.evaluation} />}
        {tab === "Live" && <LiveView />}
        {tab === "Incidents" && <IncidentsView key={focus?.nonce ?? 0} recorded={data?.incidents ?? null} recordedLoading={!data && !err} focus={focus} />}
        {data && tab === "Refund queue" && <RefundView data={data.refund} />}
        {data && tab === "Architecture" && <ArchitectureView data={data} />}
        {data && tab === "Interview notes" && <Card><Markdown text={data.notes} /></Card>}
      </main>
      <footer>
        Recorded data are real artifacts exported by <code>scripts/export_dashboard_data.py</code> from a pipeline run; the only
        simulated data are RefundGuard's synthetic claims, labelled as such. Mitigations are suggestions only.
      </footer>
    </div>
  );
}
