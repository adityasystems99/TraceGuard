/* ===== 45-console.js ===== */
(function () {
'use strict';
// TraceGuard System Console (#tgSystemApp). One shared, in-page SIMULATION drives six views:
// Command Center, Observability, Predictive, Distributed, Incident Response and Backend Jobs & API.
// Rendering model: an action changes the simulation state and marks named regions dirty; one rAF
// flush rewrites only the dirty regions of the visible view (innerHTML is skipped when unchanged).
// Charts are canvases sized by ResizeObserver and redrawn only when visible and changed.
// Nothing here is live data: the console is labelled SIMULATED and charts "Simulated telemetry".

var util = TG.util;
var esc = util.esc;
var root = document.getElementById('tgSystemApp');
if (!root) { return; }
function $(id) { return document.getElementById(id); }

// ===================================================================== constants
var C = { ink: '#141413', ivory: '#F6F4EE', obs: '#2563EB', pred: '#D97706', dist: '#0D9488', inc: '#C43D2B' };
var TICK_MS = 1350;          // simulation step while the console is open and LIVE
var SLO_P99 = 400;           // end-to-end checkout p99 ceiling (ms) in the simulated model
var SAT_LIMIT = 85;          // saturation breach threshold (%)
var HIST = 64;               // saturation points kept per service
var LAT_POINTS = 240;        // end-to-end p99 points kept for the overview chart
var RANGES = { '15m': { pts: 48, min: 15 }, '1h': { pts: 96, min: 60 }, '6h': { pts: 160, min: 360 }, '24h': { pts: 240, min: 1440 } };
var VIEWS = {
  overview: { el: 'tgcViewOverview', eyebrow: '00 · Command Center', title: 'Command Center', color: C.ink },
  obs: { el: 'tgcViewObs', eyebrow: '01 · Observability', title: 'Microservice Reliability & Observability', color: C.obs },
  pred: { el: 'tgcViewPred', eyebrow: '02 · Predictive detection', title: 'Predictive Failure Detection', color: C.pred },
  dist: { el: 'tgcViewDist', eyebrow: '03 · Distributed systems', title: 'Distributed Systems', color: C.dist },
  inc: { el: 'tgcViewInc', eyebrow: '04 · Incident response', title: 'Incident Response', color: C.inc },
  jobs: { el: 'tgcViewJobs', eyebrow: '05 · Backend', title: 'Backend Jobs & API', color: C.ink },
  // Rendered by 47-live.js from the real API and agent (no simulation).
  live: { el: 'tgcViewLive', eyebrow: '06 · Live backend', title: 'Live TraceGuard', color: C.dist }
};

// The simulated checkout path. x/y place each node in the wide 822x380 topology (left to right);
// cx/cy in the compact 400x400 one used below 640 px (top to bottom).
var SERVICES = [
  { id: 'edge-gateway', tier: 'Ingress', region: 'us-east-1', x: 90, y: 190, cx: 100, cy: 40, budget: 84, signal: 'queue_consumer_lag', base: { rps: 1840, p99: 86, err: 0.06, sat: 38 } },
  { id: 'auth-svc', tier: 'Identity', region: 'us-east-1', x: 305, y: 80, cx: 100, cy: 150, budget: 91, signal: 'heap_gc_pause', base: { rps: 1210, p99: 42, err: 0.03, sat: 31 } },
  { id: 'checkout-svc', tier: 'Orders', region: 'us-east-1', x: 305, y: 250, cx: 300, cy: 150, budget: 63, signal: 'retry_ratio', base: { rps: 640, p99: 118, err: 0.09, sat: 46 } },
  { id: 'pricing-engine', tier: 'Pricing', region: 'us-east-1', x: 520, y: 92, cx: 100, cy: 260, budget: 88, signal: 'retry_ratio', base: { rps: 590, p99: 61, err: 0.02, sat: 34 } },
  { id: 'payment-db-primary', tier: 'Datastore', region: 'us-east-1', x: 520, y: 250, cx: 300, cy: 260, budget: 72, signal: 'conn_pool_slope', base: { rps: 410, p99: 22, err: 0.01, sat: 52 } },
  { id: 'notification-q', tier: 'Queue', region: 'us-east-1', x: 520, y: 340, cx: 300, cy: 40, budget: 95, signal: 'queue_consumer_lag', base: { rps: 380, p99: 12, err: 0.01, sat: 22 } },
  { id: 'payment-replica-03', tier: 'Read replica', region: 'us-east-2', x: 735, y: 171, cx: 200, cy: 370, budget: 97, signal: 'conn_pool_slope', base: { rps: 260, p99: 9, err: 0, sat: 28 } }
];
var EDGES = [
  ['edge-gateway', 'auth-svc'], ['edge-gateway', 'checkout-svc'], ['checkout-svc', 'pricing-engine'],
  ['checkout-svc', 'payment-db-primary'], ['checkout-svc', 'notification-q'],
  ['payment-db-primary', 'payment-replica-03'], ['pricing-engine', 'payment-replica-03']
];

// Fault catalogue. effects: per-service multipliers on latency, error ratio, saturation and rps.
var FAULTS = {
  db: { label: 'DB Pool Surge', sev: 'SEV-2', svc: 'payment-db-primary', signal: 'conn_pool_slope',
    title: 'Connection pool exhaustion on payment-db-primary',
    hypothesis: 'Slow queries hold connections on payment-db-primary until the pool saturates; checkout-svc then queues on connection acquire, which pushes end-to-end p99 over the SLO ceiling.',
    effects: { 'payment-db-primary': { lat: 9, err: 8, sat: 1.8 }, 'checkout-svc': { lat: 2.1, err: 4, sat: 1.3 }, 'payment-replica-03': { lat: 1.6, sat: 1.25 } } },
  retry: { label: 'Retry Storm', sev: 'SEV-2', svc: 'checkout-svc', signal: 'retry_ratio', retry: true,
    title: 'Retry storm amplifying load on checkout-svc',
    hypothesis: 'Timeouts on checkout-svc trigger client retries without a budget; every retry adds load on pricing-engine, which times out in turn and feeds the loop.',
    effects: { 'checkout-svc': { lat: 2.6, err: 10, sat: 1.7, rps: 2.1 }, 'pricing-engine': { lat: 2.3, err: 5, sat: 1.6, rps: 1.9 }, 'edge-gateway': { lat: 1.25, rps: 1.3 } } },
  az: { label: 'AZ Latency Spike', sev: 'SEV-1', svc: 'edge-gateway', signal: 'queue_consumer_lag',
    title: 'Cross-AZ latency spike in us-east-1',
    hypothesis: 'Network latency between us-east-1 zones slows ingress and token checks; notification-q consumers fall behind while traffic shifts to us-east-2.',
    effects: { 'edge-gateway': { lat: 3.1, err: 5, sat: 1.3 }, 'auth-svc': { lat: 2.9, err: 4, sat: 1.35 }, 'notification-q': { lat: 2.2, sat: 2.9 } } },
  spike: { label: 'Latency spike', sev: 'SEV-3', signal: 'heap_gc_pause',
    hypothesis: 'An injected latency spike on a single service: long GC pauses stall request threads, so p99 rises while throughput holds.' }
};
var SPIKE_EFFECT = { lat: 4.2, err: 4, sat: 1.35 };
var SIGNALS = ['conn_pool_slope', 'retry_ratio', 'heap_gc_pause', 'queue_consumer_lag'];

// ===================================================================== shared simulation state
var svcMap = {};
var services = SERVICES.map(function (d) {
  var s = { id: d.id, tier: d.tier, region: d.region, x: d.x, y: d.y, cx: d.cx, cy: d.cy, base: d.base, signal: d.signal, budget: d.budget,
    m: { rps: d.base.rps, p99: d.base.p99, err: d.base.err, sat: d.base.sat }, hist: [], breaker: 'CLOSED', breakerAt: Date.now() };
  for (var i = 0; i < HIST; i++) { s.hist.push(d.base.sat * (1 + util.rand(-0.03, 0.03))); }
  svcMap[d.id] = s;
  return s;
});

var regions = [
  { id: 'us-east-1', role: 'Primary', base: { lag: 4, share: 58 }, az: { lag: 96, share: 22 } },
  { id: 'us-east-2', role: 'Secondary', base: { lag: 11, share: 30 }, az: { lag: 64, share: 62 } },
  { id: 'eu-west-1', role: 'DR replica', base: { lag: 38, share: 12 }, az: { lag: 120, share: 16 } }
].map(function (r) { r.lag = r.base.lag; r.share = r.base.share; return r; });

var now0 = Date.now();
var S = {
  view: 'overview', range: '1h', live: true, horizon: 30, drawer: false,
  faults: {},                 // key -> { key, type, svc, startedAt, drain }
  lat: [],                    // end-to-end p99 history
  incidents: [
    seedIncident('INC-2039', 'SEV-3', 'pricing-engine', 'Elevated p99 on pricing-engine after a config push', 'retry_ratio',
      'A config push lowered the pricing cache TTL; cache misses raised p99 until the change was rolled back.', now0 - 5.2 * 3600e3, 684e3, 'Rollback Commit'),
    seedIncident('INC-2040', 'SEV-3', 'notification-q', 'notification-q consumer lag after a node drain', 'queue_consumer_lag',
      'A node drain evicted two consumers at once; lag built up until the replacements joined the group.', now0 - 2.1 * 3600e3, 1572e3, 'Drain Canary')
  ],
  incSeq: 2041, incFilter: 'all', incSel: 'INC-2040',
  selSvc: 'checkout-svc', selSpan: 2, trace: null,
  predFocus: null,            // null = follow the highest-risk service
  bp: { cap: 10, deadline: 300 },
  fmt: 'md', jobSel: null, dryRunning: false, chaosNote: null, curl: '', lastTick: now0
};
for (var li = 0; li < LAT_POINTS; li++) { S.lat.push(e2e(currentOf) * (1 + util.rand(-0.035, 0.035))); }

function seedIncident(id, sev, svc, title, signal, hypothesis, openedAt, ttr, action) {
  var resolvedAt = openedAt + ttr;
  return { id: id, key: 'seed', type: 'seed', sev: sev, svc: svc, status: 'resolved', title: title, signal: signal, hypothesis: hypothesis,
    openedAt: openedAt, mitigatedAt: openedAt + ttr * 0.6, resolvedAt: resolvedAt,
    stages: { obs: openedAt, ai: openedAt + 40e3, mesh: openedAt + ttr * 0.6, ir: resolvedAt },
    evidence: evidenceFor(svc, signal), actions: [{ name: action, at: openedAt + ttr * 0.6 }, { name: 'Resolve & Seal Evidence', at: resolvedAt }] };
}
function evidenceFor(svc, signal) {
  return [
    { kind: 'trace', ref: util.hex(32) },
    { kind: 'metric', ref: 'histogram_quantile(0.99, rate(span_duration_ms_bucket{service="' + svc + '"}[1m]))' },
    { kind: 'signal', ref: signal + ' (top attribution)' }
  ];
}

// ===================================================================== simulation model
function sig(x) { return 1 / (1 + Math.exp(-x)); }
function hasFault(type) { return Object.keys(S.faults).some(function (k) { return S.faults[k].type === type; }); }
function faultKey(type, svc) { return type === 'spike' ? 'spike:' + svc : type; }
function effectsOf(f) {
  if (f.type !== 'spike') { return FAULTS[f.type].effects; }
  var o = {}; o[f.svc] = SPIKE_EFFECT; return o;
}

// Backpressure model shown in the Distributed view (formula printed next to the sliders).
function retryPressure() { return 0.15 + (S.faults.retry ? 0.85 * S.faults.retry.drain : 0); }
function effLoad(p) { return 1 + (S.bp.cap / 100) * (1 + 6 * p) * Math.sqrt(S.bp.deadline / 250); }
var STORM_DEFAULT = 1 + 0.10 * 7 * Math.sqrt(300 / 250);     // full-storm load at the default settings
function stormScale() { return util.clamp((effLoad(1) - 1) / (STORM_DEFAULT - 1), 0.2, 2.2); }

// Steady-state metrics a service is moving toward, given active faults and its breaker.
function targetOf(svc, noise) {
  var b = svc.base;
  if (svc.breaker === 'OPEN') { return { rps: b.rps * 0.04, p99: b.p99, err: 0, sat: 12 }; }
  var m = { lat: 1, err: 1, sat: 1, rps: 1 };
  Object.keys(S.faults).forEach(function (k) {
    var f = S.faults[k], eff = effectsOf(f)[svc.id];
    if (!eff) { return; }
    var gain = f.drain * (FAULTS[f.type].retry ? stormScale() : 1);
    ['lat', 'err', 'sat', 'rps'].forEach(function (p) { if (eff[p]) { m[p] *= 1 + (eff[p] - 1) * gain; } });
  });
  if (svc.breaker === 'HALF-OPEN') {
    ['lat', 'err', 'sat'].forEach(function (p) { m[p] = 1 + (m[p] - 1) * 0.5; });
    m.rps *= 0.5;
  }
  var j = noise ? function () { return 1 + util.rand(-0.03, 0.03); } : function () { return 1; };
  return {
    rps: b.rps * m.rps * j(),
    p99: b.p99 * m.lat * j(),
    err: (b.err * m.err + (m.err > 1 ? 0.15 * (m.err - 1) : 0)) * j(),
    sat: Math.min(99, b.sat * m.sat * j())
  };
}
function currentOf(id) { return svcMap[id].m; }
function steadyOf(id) { return targetOf(svcMap[id], false); }

// End-to-end checkout p99, composed from the services on the request path.
function e2e(get) {
  var co = svcMap['checkout-svc'].breaker === 'OPEN' ? 25 : get('checkout-svc').p99;
  var db = svcMap['payment-db-primary'].breaker === 'OPEN' ? 14 : get('payment-db-primary').p99;
  var pr = svcMap['pricing-engine'].breaker === 'OPEN' ? 6 : get('pricing-engine').p99;
  return get('edge-gateway').p99 + 0.35 * get('auth-svc').p99 + 0.8 * co + 1.2 * db + 0.4 * pr;
}

function statusOf(svc) {
  if (svc.breaker === 'OPEN') { return 'ISOLATED'; }
  var m = svc.m, b = svc.base;
  return (m.p99 > b.p99 * 1.8 || m.err > 1 || m.sat > SAT_LIMIT) ? 'DEGRADED' : 'HEALTHY';
}

// Saturation forecast (minutes ahead): exponential approach to the steady state.
function satAt(svc, t) {
  var cur = svc.m.sat, tgt = targetOf(svc, false).sat;
  return cur + (tgt - cur) * (1 - Math.exp(-t / 8));
}
// Displayed risk: a forecast never shows certainty, so cap at 99%.
function pct(r) { return Math.min(99, Math.round(r * 100)) + '%'; }
function riskOf(svc) {
  var t = targetOf(svc, false);
  var rs = sig((satAt(svc, S.horizon) - SAT_LIMIT) / 4);
  var rl = sig((t.p99 / svc.base.p99 - 2.2) / 0.25);
  var re = sig((t.err - 1) / 0.25);
  var r = 1 - (1 - rs) * (1 - rl) * (1 - re);
  return svc.breaker === 'OPEN' ? r * 0.12 : r;
}
// Minutes until a projected breach (saturation or latency), 0 if breaching now, null if none in horizon.
function etaOf(svc) {
  if (svc.breaker === 'OPEN') { return null; }
  var cur = svc.m.p99 / svc.base.p99, tgt = targetOf(svc, false).p99 / svc.base.p99;
  if (svc.m.sat >= SAT_LIMIT || cur >= 2.2) { return 0; }
  for (var t = 1; t <= S.horizon; t++) {
    if (satAt(svc, t) >= SAT_LIMIT || cur + (tgt - cur) * (1 - Math.exp(-t / 6)) >= 2.2) { return t; }
  }
  return null;
}
function focusSvc() {
  if (S.predFocus) { return svcMap[S.predFocus]; }
  var best = svcMap['payment-db-primary'], br = 0.1;
  services.forEach(function (s) { var r = riskOf(s); if (s.breaker !== 'OPEN' && r > br) { br = r; best = s; } });
  return best;
}
function attribution() {
  var w = { conn_pool_slope: 0.6, retry_ratio: 0.5, heap_gc_pause: 0.45, queue_consumer_lag: 0.4 };
  Object.keys(S.faults).forEach(function (k) {
    var f = S.faults[k];
    if (f.type === 'db') { w.conn_pool_slope += 3 * f.drain; }
    if (f.type === 'retry') { w.retry_ratio += 3 * f.drain * stormScale(); }
    if (f.type === 'az') { w.queue_consumer_lag += 2.4 * f.drain; w.heap_gc_pause += 0.5 * f.drain; }
    if (f.type === 'spike') { w.heap_gc_pause += 2.4 * f.drain; }
  });
  var sum = SIGNALS.reduce(function (a, k) { return a + w[k]; }, 0);
  return SIGNALS.map(function (k) { return { k: k, v: w[k] / sum }; });
}
function quorum() { return regions.filter(function (r) { return !regionDegraded(r); }).length; }
function regionDegraded(r) { return r.id === 'us-east-1' && hasFault('az'); }
function cascades() {
  return EDGES.filter(function (e) { return statusOf(svcMap[e[0]]) === 'DEGRADED' && statusOf(svcMap[e[1]]) === 'DEGRADED'; }).length;
}
function openBreakers() { return services.filter(function (s) { return s.breaker === 'OPEN'; }).length; }
function availability() {
  var tot = 0, bad = 0;
  services.forEach(function (s) { if (s.breaker !== 'OPEN') { tot += s.m.rps; bad += s.m.rps * s.m.err; } });
  return 100 - bad / tot;
}
function latForecast(k) {
  var cur = S.lat[S.lat.length - 1], tgt = e2e(steadyOf), tau = Math.max(2, k / 5), out = [];
  for (var i = 1; i <= k; i++) { out.push(cur + (tgt - cur) * (1 - Math.exp(-i / tau))); }
  return out;
}
function minEta() {
  var best = null;
  services.forEach(function (s) { var e = etaOf(s); if (e != null && (best == null || e < best.eta)) { best = { eta: e, svc: s }; } });
  return best;
}

// One simulation step: metrics move toward their targets, histories advance, budgets burn.
function step() {
  services.forEach(function (s) {
    var t = targetOf(s, true);
    ['rps', 'p99', 'err', 'sat'].forEach(function (p) { s.m[p] = util.damp(s.m[p], t[p], 0.55, 1); });
    s.hist.push(s.m.sat);
    if (s.hist.length > HIST) { s.hist.shift(); }
    s.budget = Math.max(0, s.budget - Math.max(0, s.m.err - 0.1) * 0.08);
  });
  var az = hasFault('az'), db = hasFault('db');
  regions.forEach(function (r) {
    var lag = (az ? r.az.lag : r.base.lag) * (db && r.id !== 'us-east-1' ? 4.5 : 1);
    r.lag = util.damp(r.lag, lag * (1 + util.rand(-0.05, 0.05)), 0.55, 1);
    r.share = util.damp(r.share, az ? r.az.share : r.base.share, 0.55, 1);
  });
  S.lat.push(e2e(currentOf));
  if (S.lat.length > LAT_POINTS) { S.lat.shift(); }
  S.lastTick = Date.now();
  charts.forEach(function (c) { c.shift = util.reducedMotion() ? 0 : 1; c.dirty = true; });
  invalidate(TICK_REGIONS);
}

// ===================================================================== actions
function inject(type, svcId) {
  var def = FAULTS[type];
  svcId = svcId || def.svc;
  var key = faultKey(type, svcId);
  if (S.faults[key]) { TG.toast((def.label) + ' is already active on ' + svcId + '.', 'warn'); return; }
  S.faults[key] = { key: key, type: type, svc: svcId, startedAt: Date.now(), drain: 1 };
  var inc = openIncident(type, svcId);
  S.chaosNote = { inc: inc.id, at: Date.now(), label: type === 'spike' ? def.label + ' on ' + svcId : def.label };
  newTrace();
  afterChange();
  TG.toast('Simulated fault: ' + (type === 'spike' ? 'latency spike' : def.label) + ' on ' + svcId + ' · ' + inc.id + ' opened', 'warn');
  if (!S.live) { TG.toast('The stream is paused: switch to LIVE to watch the effect.', 'info'); }
}

function openIncident(type, svcId) {
  var key = faultKey(type, svcId);
  var open = S.incidents.filter(function (i) { return i.key === key && i.status !== 'resolved'; })[0];
  if (open) { open.status = 'active'; S.incSel = open.id; emitIncident(open); return open; }
  var def = FAULTS[type], t = Date.now();
  var inc = { id: 'INC-' + (S.incSeq++), key: key, type: type, sev: def.sev, svc: svcId, status: 'active',
    title: type === 'spike' ? 'Latency spike injected on ' + svcId : def.title, signal: def.signal, hypothesis: def.hypothesis,
    openedAt: t, mitigatedAt: null, resolvedAt: null, stages: { obs: t, ai: t, mesh: null, ir: null },
    evidence: evidenceFor(svcId, def.signal), actions: [], drained: false };
  S.incidents.unshift(inc);
  S.incSel = inc.id;
  emitIncident(inc);
  return inc;
}
function emitIncident(inc) { TG.bus.emit('incident:changed', inc); invalidate(INCIDENT_REGIONS); }

function mitigate(inc, action) {
  var t = Date.now();
  if (inc.status === 'active') { inc.status = 'mitigated'; inc.mitigatedAt = t; }
  if (!inc.stages.mesh) { inc.stages.mesh = t; }
  if (action) { inc.actions.push({ name: action, at: t }); }
}

// Clear every fault, close every breaker; open incidents become mitigated.
function restoreBaseline() {
  S.faults = {};
  services.forEach(function (s) { if (s.breaker !== 'CLOSED') { s.breaker = 'CLOSED'; s.breakerAt = Date.now(); } });
  S.incidents.forEach(function (i) { if (i.status === 'active') { mitigate(i, 'Restore Nominal'); } });
  newTrace();
}

function setBreaker(svcId, state, quiet) {
  var s = svcMap[svcId];
  if (!s || s.breaker === state) { return; }
  s.breaker = state;
  s.breakerAt = Date.now();
  if (state === 'OPEN') {
    S.incidents.forEach(function (i) {
      if (i.status !== 'resolved' && S.faults[i.key] && effectsOf(S.faults[i.key])[svcId]) { mitigate(i, 'Breaker OPEN on ' + svcId); }
    });
  }
  newTrace();
  afterChange();
  if (!quiet) {
    TG.toast('Circuit breaker ' + state + ' on ' + svcId + ' (simulated)', state === 'OPEN' ? 'ok' : (state === 'HALF-OPEN' ? 'warn' : 'info'));
  }
}

function playbook(kind) {
  var inc = selectedIncident();
  if (!inc || inc.status === 'resolved') { return; }
  var f = S.faults[inc.key];
  if (kind === 'drain' && f) {
    f.drain = 0.4; inc.drained = true;
    mitigate(inc, 'Drain Canary');
    TG.toast('Simulated playbook: canary drained for ' + inc.id + ' (fault impact reduced)', 'ok');
  } else if (kind === 'rollback' && f) {
    delete S.faults[inc.key];
    mitigate(inc, 'Rollback Commit');
    newTrace();
    TG.toast('Simulated playbook: commit rolled back for ' + inc.id + ' (fault removed)', 'ok');
  } else if (kind === 'resolve') {
    restoreBaseline();
    var t = Date.now();
    if (!inc.stages.mesh) { inc.stages.mesh = t; }
    inc.status = 'resolved';
    inc.resolvedAt = t;
    inc.stages.ir = t;
    inc.actions.push({ name: 'Resolve & Seal Evidence', at: t });
    TG.toast(inc.id + ' resolved · healthy baseline restored · evidence sealed (simulated)', 'ok');
  } else { return; }
  emitIncident(inc);
  afterChange();
}

// After a discrete action: step at once when LIVE so the effect starts now, then re-render.
function afterChange() {
  if (S.live && isOpen()) { step(); }
  invalidate(ALL_REGIONS);
  charts.forEach(function (c) { c.dirty = true; });
}

function newTrace() { S.trace = buildTrace(); }

// One sampled checkout trace (exemplar), built from the steady state at capture time.
function buildTrace() {
  var g = steadyOf, open = function (id) { return svcMap[id].breaker === 'OPEN'; };
  var auth = g('auth-svc').p99 * 0.7, pricing = g('pricing-engine').p99 * 0.75, db = g('payment-db-primary').p99 * 1.1;
  var coOpen = open('checkout-svc');
  var tAuth = 3, tCo = tAuth + auth + 2, tPr = tCo + 5;
  var prDur = open('pricing-engine') ? 0.9 : pricing;
  var tDb = tPr + prDur + 3;
  var dbDur = open('payment-db-primary') ? 0.9 : db;
  var coEnd = coOpen ? tCo + 1.2 : tDb + dbDur + 4 + g('checkout-svc').p99 * 0.12;
  var total = coEnd + 6 + g('edge-gateway').p99 * 0.18;
  function span(svc, name, kind, start, d, parent, skipped) {
    var s = svcMap[svc], err = !skipped && (s.breaker === 'OPEN' || g(svc).err > 1);
    return { svc: svc, name: name, kind: kind, start: start, dur: skipped ? 0 : d, parent: parent, skipped: !!skipped,
      error: err, breaker: s.breaker, spanId: util.hex(16) };
  }
  var spans = [
    span('edge-gateway', 'POST /api/v1/checkout', 'SERVER', 0, total, -1),
    span('auth-svc', 'auth.VerifyToken', 'SERVER', tAuth, auth, 0),
    span('checkout-svc', 'checkout.PlaceOrder', 'SERVER', tCo, coEnd - tCo, 0),
    span('pricing-engine', 'pricing.Quote', 'CLIENT', tPr, prDur, 2, coOpen),
    span('payment-db-primary', 'SELECT payment_intents', 'CLIENT', tDb, dbDur, 2, coOpen)
  ];
  return { id: util.hex(32), at: Date.now(), total: total, spans: spans };
}

function selectedIncident() {
  return S.incidents.filter(function (i) { return i.id === S.incSel; })[0] || S.incidents[0] || null;
}

// ===================================================================== formatting helpers
function pad2(n) { return (n < 10 ? '0' : '') + n; }
function fmtInt(n) { return Math.round(n).toLocaleString('en-US'); }
function fmtMs(v) { return v >= 1000 ? (v / 1000).toFixed(2) + ' s' : Math.round(v) + ' ms'; }
function clock(t) { return new Date(t).toLocaleTimeString('en-GB', { hour12: false }); }
function dur(ms) {
  var s = Math.max(0, Math.round(ms / 1000)), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? h + 'h ' + pad2(m) + 'm' : m + 'm ' + pad2(s % 60) + 's';
}
function pill(text, cls) { return '<span class="tg-pill ' + cls + '">' + esc(text) + '</span>'; }
function bar(frac, color) {
  return '<span class="tgc-track"><span class="tgc-fill" style="transform:scaleX(' + util.clamp(frac, 0, 1).toFixed(4) +
    ');background:' + color + '"></span></span>';
}
var STATUS_CLS = { HEALTHY: 'tgc-p-ok', DEGRADED: 'tgc-p-bad', ISOLATED: 'tgc-p-iso' };
var SEV_CLS = { 'SEV-1': 'tgc-p-bad', 'SEV-2': 'tgc-p-vline', 'SEV-3': 'tgc-p-aline' };
var INC_CLS = { active: 'tgc-p-bad', mitigated: 'tgc-p-warn', resolved: 'tgc-p-line' };
var MODE_CLS = { LIVE: 'tgc-p-obs', SIMULATED: 'tgc-p-aline', BOOT: 'tgc-p-line' };
var BREAKER_COLOR = { CLOSED: C.ink, 'HALF-OPEN': C.pred, OPEN: C.dist };
function incTime(i) { return i.resolvedAt ? 'MTTR ' + dur(i.resolvedAt - i.openedAt) : 'open ' + dur(Date.now() - i.openedAt); }

var mqDesktop = window.matchMedia('(min-width: 1024px)');
var mqCompact = window.matchMedia('(max-width: 639px)');

// ===================================================================== region registry + render loop
var R = {};                 // name -> { view (null = global), fn, free (render even while pointer is held) }
var dirty = {};
var holding = false;        // pointer held inside the console: defer innerHTML swaps under the cursor
var rafId = 0, lastFrame = 0;
function region(name, view, fn, free) { R[name] = { view: view, fn: fn, free: !!free }; }
function invalidate(names) { names.forEach(function (n) { dirty[n] = 1; }); schedule(); }
function schedule() { if (!rafId && isOpen()) { rafId = requestAnimationFrame(frame); } }

// Swap an element's HTML only when it changed, and keep keyboard focus on the same logical control.
function patch(el, html) {
  if (!el || el._tgcHtml === html) { return; }
  var a = document.activeElement, key = a && a !== el && el.contains(a) ? a.getAttribute('data-k') : null;
  el.innerHTML = html;
  el._tgcHtml = html;
  if (key) {
    var n = el.querySelector('[data-k="' + key + '"]');
    if (n) { try { n.focus({ preventScroll: true }); } catch (e) { /* element not focusable */ } }
  }
}
function setText(el, text) { if (el && el.textContent !== text) { el.textContent = text; } }

function frame(now) {
  rafId = 0;
  if (!isOpen()) { lastFrame = 0; return; }
  var dt = lastFrame ? Math.min(0.05, (now - lastFrame) / 1000) : 1 / 60;
  lastFrame = now;
  Object.keys(dirty).forEach(function (n) {
    var r = R[n];
    if (!r) { delete dirty[n]; return; }
    if ((r.view && r.view !== S.view) || (holding && !r.free)) { return; }
    delete dirty[n];
    r.fn();
  });
  var again = false;
  charts.forEach(function (c) {
    if (c.view !== S.view || !c.w || !c.h) { return; }
    if (c.shift > 0) {
      c.shift = util.damp(c.shift, 0, 9, dt);
      if (c.shift < 0.002) { c.shift = 0; }
      c.dirty = true;
      again = true;
    }
    if (c.dirty) { c.dirty = false; c.draw(c); }
  });
  if (again) { schedule(); } else { lastFrame = 0; }
}

// ===================================================================== charts (canvas)
var charts = [];
function chart(hostId, canvasId, view, draw) {
  var c = { host: $(hostId), canvas: $(canvasId), view: view, draw: draw, w: 0, h: 0, dpr: 1, dirty: true, shift: 0 };
  c.ctx = c.canvas.getContext('2d');
  charts.push(c);
  return c;
}
function beginDraw(c) {
  var ctx = c.ctx;
  ctx.setTransform(c.dpr, 0, 0, c.dpr, 0, 0);
  ctx.clearRect(0, 0, c.w, c.h);
  ctx.font = '10px "JetBrains Mono", ui-monospace, monospace';
  ctx.textBaseline = 'middle';
  return ctx;
}
function hline(ctx, x0, x1, y, color, dash, width) {
  ctx.save();
  ctx.strokeStyle = color; ctx.lineWidth = width || 1; ctx.setLineDash(dash || []);
  ctx.beginPath(); ctx.moveTo(x0, Math.round(y) + 0.5); ctx.lineTo(x1, Math.round(y) + 0.5); ctx.stroke();
  ctx.restore();
}
function label(ctx, text, x, y, align, color) {
  ctx.fillStyle = color || 'rgba(20,20,19,.45)';
  ctx.textAlign = align || 'left';
  ctx.fillText(text, x, y);
}
function rangeLabel(min) { return min >= 60 ? (min / 60) + 'h' : min + 'm'; }
function niceMax(v, step) { return Math.ceil(v / step) * step; }

// "P99 Latency & Predictive Risk Trajectory": observed area, dashed amber forecast, dashed SLO ceiling.
function drawLatency(c) {
  var ctx = beginDraw(c), w = c.w, h = c.h, rg = RANGES[S.range];
  var obs = S.lat.slice(-rg.pts), k = Math.round(rg.pts / 4), fc = latForecast(k);
  var pad = { l: 44, r: 12, t: 24, b: 24 }, pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
  var sx = pw / (obs.length - 1 + k);
  var hi = Math.max(SLO_P99 * 1.2, Math.max.apply(null, obs), Math.max.apply(null, fc));
  var stepV = hi > 700 ? 200 : 100, vmax = niceMax(hi * 1.05, stepV);
  var y = function (v) { return pad.t + ph - (v / vmax) * ph; };
  var xNow = pad.l + (obs.length - 1) * sx, off = c.shift * sx;
  for (var g = 0; g <= vmax; g += stepV) {
    hline(ctx, pad.l, w - pad.r, y(g), g === 0 ? 'rgba(20,20,19,.28)' : 'rgba(20,20,19,.07)');
    label(ctx, String(g), pad.l - 8, y(g), 'right');
  }
  label(ctx, 'ms', pad.l - 8, 8, 'right');
  ctx.fillStyle = 'rgba(217,119,6,.05)';
  ctx.fillRect(xNow, pad.t, w - pad.r - xNow, ph);
  ctx.save();
  ctx.beginPath(); ctx.rect(pad.l, pad.t - 4, pw, ph + 8); ctx.clip();
  var px = function (i) { return pad.l + i * sx + off; };
  var grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + ph);
  grad.addColorStop(0, 'rgba(37,99,235,.20)'); grad.addColorStop(1, 'rgba(37,99,235,0)');
  ctx.beginPath(); ctx.moveTo(px(0), y(0));
  obs.forEach(function (v, i) { ctx.lineTo(px(i), y(v)); });
  ctx.lineTo(px(obs.length - 1), y(0)); ctx.closePath();
  ctx.fillStyle = grad; ctx.fill();
  ctx.beginPath();
  obs.forEach(function (v, i) { if (i) { ctx.lineTo(px(i), y(v)); } else { ctx.moveTo(px(i), y(v)); } });
  ctx.strokeStyle = C.obs; ctx.lineWidth = 1.6; ctx.lineJoin = 'round'; ctx.stroke();
  var lx = px(obs.length - 1), ly = y(obs[obs.length - 1]);
  ctx.beginPath(); ctx.moveTo(lx, ly);
  fc.forEach(function (v, i) { ctx.lineTo(lx + (i + 1) * sx, y(v)); });
  ctx.setLineDash([5, 4]); ctx.strokeStyle = C.pred; ctx.lineWidth = 1.6; ctx.stroke(); ctx.setLineDash([]);
  ctx.beginPath(); ctx.arc(lx, ly, 3, 0, Math.PI * 2); ctx.fillStyle = C.obs; ctx.fill();
  ctx.restore();
  hline(ctx, pad.l, w - pad.r, y(SLO_P99), C.inc, [4, 4], 1.2);
  label(ctx, 'SLO ' + SLO_P99 + ' ms', w - pad.r - 2, y(SLO_P99) - 9, 'right', C.inc);
  ctx.fillStyle = 'rgba(20,20,19,.25)'; ctx.fillRect(Math.round(xNow), pad.t, 1, ph);
  label(ctx, '−' + rangeLabel(rg.min), pad.l, h - 9, 'left');
  label(ctx, 'now', xNow, h - 9, 'center', C.ink);
  label(ctx, '+' + rangeLabel(Math.round(rg.min / 4)), w - pad.r, h - 9, 'right', C.pred);
}

// "Actual vs. Predicted Saturation Corridor": amber band, observed line, dashed midpoint, 85% threshold.
function drawSat(c) {
  var ctx = beginDraw(c), w = c.w, h = c.h, svc = focusSvc(), H = S.horizon;
  var obs = svc.hist.slice(-48);
  var pad = { l: 40, r: 12, t: 16, b: 24 }, pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
  var futW = pw * (H / (60 + H)), xNow = pad.l + pw - futW, sx = (xNow - pad.l) / (obs.length - 1);
  var y = function (v) { return pad.t + ph - (util.clamp(v, 0, 100) / 100) * ph; };
  var faulty = Object.keys(S.faults).length > 0 && svc.breaker !== 'OPEN';
  for (var g = 0; g <= 100; g += 25) {
    hline(ctx, pad.l, w - pad.r, y(g), g === 0 ? 'rgba(20,20,19,.28)' : 'rgba(20,20,19,.07)');
    label(ctx, g + '%', pad.l - 8, y(g), 'right');
  }
  ctx.fillStyle = 'rgba(196,61,43,.05)';
  ctx.fillRect(pad.l, pad.t, pw, y(SAT_LIMIT) - pad.t);
  var steps = 40, pts = [];
  for (var i = 0; i <= steps; i++) {
    var t = (i / steps) * H, mid = satAt(svc, t), half = 1.2 + 0.1 * t * (faulty ? 2 : 1);
    pts.push({ x: xNow + (i / steps) * futW, mid: mid, lo: mid - half, hi: mid + half, t: t });
  }
  ctx.save();
  ctx.beginPath(); ctx.rect(pad.l, pad.t - 4, pw, ph + 8); ctx.clip();
  var off = c.shift * sx;
  ctx.beginPath();
  pts.forEach(function (p, j) { if (j) { ctx.lineTo(p.x + off, y(p.hi)); } else { ctx.moveTo(p.x + off, y(p.hi)); } });
  for (var b = pts.length - 1; b >= 0; b--) { ctx.lineTo(pts[b].x + off, y(pts[b].lo)); }
  ctx.closePath(); ctx.fillStyle = 'rgba(217,119,6,.18)'; ctx.fill();
  ctx.beginPath();
  pts.forEach(function (p, j) { if (j) { ctx.lineTo(p.x + off, y(p.mid)); } else { ctx.moveTo(p.x + off, y(p.mid)); } });
  ctx.setLineDash([5, 4]); ctx.strokeStyle = C.pred; ctx.lineWidth = 1.6; ctx.stroke(); ctx.setLineDash([]);
  ctx.beginPath();
  obs.forEach(function (v, k) { var x = pad.l + k * sx + off; if (k) { ctx.lineTo(x, y(v)); } else { ctx.moveTo(x, y(v)); } });
  ctx.strokeStyle = C.ink; ctx.lineWidth = 1.7; ctx.lineJoin = 'round'; ctx.stroke();
  ctx.beginPath(); ctx.arc(xNow + off, y(obs[obs.length - 1]), 3, 0, Math.PI * 2); ctx.fillStyle = C.ink; ctx.fill();
  var eta = etaOf(svc);
  if (eta) {
    var ex = xNow + (eta / H) * futW + off, ey = y(satAt(svc, eta));
    ctx.beginPath(); ctx.arc(ex, ey, 4, 0, Math.PI * 2); ctx.fillStyle = C.inc; ctx.fill();
    label(ctx, 'T-' + eta + 'm', ex, ey - 12, 'center', C.inc);
  }
  ctx.restore();
  hline(ctx, pad.l, w - pad.r, y(SAT_LIMIT), C.inc, [4, 4], 1.2);
  label(ctx, 'breach ' + SAT_LIMIT + '%', pad.l + 6, y(SAT_LIMIT) - 9, 'left', C.inc);
  ctx.fillStyle = 'rgba(20,20,19,.25)'; ctx.fillRect(Math.round(xNow), pad.t, 1, ph);
  label(ctx, '−60m', pad.l, h - 9, 'left');
  label(ctx, 'now', xNow, h - 9, 'center', C.ink);
  label(ctx, '+' + H + 'm', w - pad.r, h - 9, 'right', C.pred);
}

var latChart = chart('tgcLatHost', 'tgcLatCanvas', 'overview', drawLatency);
var satChart = chart('tgcSatHost', 'tgcSatCanvas', 'pred', drawSat);
if (typeof ResizeObserver !== 'undefined') {
  var ro = new ResizeObserver(function (entries) {
    entries.forEach(function (en) {
      var c = charts.filter(function (x) { return x.host === en.target; })[0];
      var w = Math.round(en.contentRect.width), h = Math.round(en.contentRect.height);
      if (!c || (w === c.w && h === c.h && c.dpr === util.dpr())) { return; }
      c.w = w; c.h = h; c.dpr = util.dpr();
      c.canvas.width = Math.max(1, Math.round(w * c.dpr));
      c.canvas.height = Math.max(1, Math.round(h * c.dpr));
      c.dirty = true;
    });
    schedule();
  });
  charts.forEach(function (c) { ro.observe(c.host); });
}

// ===================================================================== global regions
region('nav', null, function () {
  root.querySelectorAll('#tgcNavList [data-view]').forEach(function (b) {
    if (b.getAttribute('data-view') === S.view) { b.setAttribute('aria-current', 'page'); } else { b.removeAttribute('aria-current'); }
  });
  var open = S.incidents.filter(function (i) { return i.status !== 'resolved'; }).length;
  var inc = $('tgcIncBadge');
  setText(inc, String(open));
  inc.classList.toggle('is-hot', open > 0);
  setText($('tgcJobBadge'), String(TG.jobs.count()));
}, true);

region('rail', null, function () {
  setText($('tgcNodeId'), TG.state.nodeId || 'not registered');
  setText($('tgcUserLabel'), TG.state.userName || 'guest operator');
}, true);

region('bar', null, function () {
  var v = VIEWS[S.view];
  setText($('tgcEyebrow'), v.eyebrow);
  setText($('tgcTitle'), v.title);
  setText($('tgcCluster'), TG.state.clusterId || 'tg-prod-eu-1');
  $('tgcBar').style.setProperty('--acc', v.color);
  root.querySelectorAll('#tgcRange [data-range]').forEach(function (b) {
    b.setAttribute('aria-pressed', String(b.getAttribute('data-range') === S.range));
  });
  var live = $('tgcLive');
  live.setAttribute('aria-pressed', String(S.live));
  setText($('tgcLiveLabel'), S.live ? 'Streaming' : 'Paused');
  // View 06 shows real backend data: the simulation's range and stream controls do not apply there.
  var real = S.view === 'live', sim = $('tgcSimPill');
  $('tgcRange').style.display = real ? 'none' : '';
  live.style.display = real ? 'none' : '';
  sim.classList.toggle('is-real', real);
  setText(sim, real ? 'Live data' : 'Simulated');
  sim.title = real ? 'This view shows data from the real TraceGuard API and incident agent' : 'Every number in this view is generated in the page';
}, true);

// ===================================================================== view 00: command center
region('kpis', 'overview', function () {
  var avail = availability(), lead = minEta(), casc = cascades(), q = quorum();
  var resolved = S.incidents.filter(function (i) { return i.resolvedAt; });
  var mttr = resolved.length ? resolved.reduce(function (a, i) { return a + (i.resolvedAt - i.openedAt); }, 0) / resolved.length : 0;
  var active = S.incidents.filter(function (i) { return i.status === 'active'; }).length;
  var mitigated = S.incidents.filter(function (i) { return i.status === 'mitigated'; }).length;
  var top = services.reduce(function (a, s) { return s.breaker !== 'OPEN' && riskOf(s) > riskOf(a) ? s : a; }, services[0]);
  var cards = [
    { view: 'obs', color: C.obs, eyebrow: '01 · Observability', label: 'Availability SLO', value: avail.toFixed(2) + '%', alert: avail < 99.9,
      sub: 'target 99.90% · p99 ' + fmtMs(S.lat[S.lat.length - 1]) },
    { view: 'pred', color: C.pred, eyebrow: '02 · Predictive AI', label: 'Breach lead time',
      value: !lead ? 'Clear' : (lead.eta === 0 ? 'Breaching' : 'T-' + lead.eta + ' min'), alert: !!lead,
      sub: lead ? lead.svc.id + ' · risk ' + pct(riskOf(lead.svc)) : 'max risk ' + pct(riskOf(top)) + ' · +' + S.horizon + 'm horizon' },
    { view: 'dist', color: C.dist, eyebrow: '03 · Distributed', label: 'Cascading failures', value: String(casc), alert: casc > 0,
      sub: 'quorum ' + q + '/3 · ' + openBreakers() + ' breakers open' },
    { view: 'inc', color: C.inc, eyebrow: '04 · Incident IR', label: 'Mean time to resolve', value: mttr ? dur(mttr) : '—', alert: false,
      sub: active + ' active · ' + mitigated + ' mitigated' }
  ];
  patch($('tgcKpis'), cards.map(function (c) {
    return '<button type="button" class="tgc-kpi" data-view="' + c.view + '" data-k="kpi-' + c.view + '" style="--acc:' + c.color + '">' +
      '<span class="tgc-kpi-bar" aria-hidden="true"></span>' +
      '<span class="tgc-k">' + esc(c.eyebrow) + '</span>' +
      '<span class="tgc-kpi-l">' + esc(c.label) + '</span>' +
      '<span class="tgc-kpi-v tgc-num' + (c.alert ? ' is-alert' : '') + '">' + esc(c.value) + '</span>' +
      '<span class="tgc-kpi-s">' + esc(c.sub) + '</span>' +
      '<span class="tgc-kpi-go" aria-hidden="true">Open view <span>→</span></span></button>';
  }).join(''));
});

region('chaos', 'overview', function () {
  var any = Object.keys(S.faults).length > 0 || services.some(function (s) { return s.breaker !== 'CLOSED'; });
  root.querySelectorAll('#tgcChaos [data-fault]').forEach(function (b) {
    var type = b.getAttribute('data-fault');
    if (type === 'restore') { b.disabled = !any; return; }
    var on = !!S.faults[type];
    b.setAttribute('aria-pressed', String(on));
    setText(b.querySelector('.tgc-chaos-s span:last-child'), on ? 'Active' : 'Inject');
  });
  var n = S.chaosNote;
  patch($('tgcChaosNote'), n
    ? esc(n.label) + ' at ' + esc(clock(n.at)) + ' opened <button type="button" class="tgc-link" data-inc="' + esc(n.inc) + '" data-k="chaos-inc">' + esc(n.inc) + ' →</button>'
    : 'Each fault shifts the shared model: every view reacts and an incident opens automatically.');
});

region('latLegend', 'overview', function () {
  var cur = S.lat[S.lat.length - 1], fc = latForecast(Math.round(RANGES[S.range].pts / 4));
  var peak = Math.max.apply(null, fc);
  patch($('tgcLatLegend'),
    '<span><span class="tgc-k">p99 now</span> <b class="tgc-num' + (cur > SLO_P99 ? ' text-verm' : '') + '">' + esc(fmtMs(cur)) + '</b></span>' +
    '<span><span class="tgc-k">forecast peak</span> <b class="tgc-num' + (peak > SLO_P99 ? ' text-verm' : '') + '">' + esc(fmtMs(peak)) + '</b></span>');
});

region('readiness', 'overview', function () {
  var deg = services.filter(function (s) { return statusOf(s) === 'DEGRADED'; }).length;
  var maxRisk = services.reduce(function (a, s) { return Math.max(a, riskOf(s)); }, 0);
  var active = S.incidents.filter(function (i) { return i.status === 'active'; }).length;
  var mitigated = S.incidents.filter(function (i) { return i.status === 'mitigated'; }).length;
  var rows = [
    { d: TG.domains[0], v: 100 - 14 * deg },
    { d: TG.domains[1], v: 100 - 45 * maxRisk },
    { d: TG.domains[2], v: (quorum() / 3) * 100 - 18 * cascades() - 4 * openBreakers() },
    { d: TG.domains[3], v: 100 - 22 * active - 8 * mitigated }
  ];
  patch($('tgcReadiness'), rows.map(function (r) {
    var v = Math.round(util.clamp(r.v, 5, 100)), word = v >= 85 ? 'Ready' : (v >= 60 ? 'Watch' : 'At risk');
    return '<li class="tgc-ready">' +
      '<div class="flex items-baseline justify-between gap-3"><span class="text-[13px] font-medium truncate">' +
      '<span class="tgc-mono text-ink/45 mr-2">' + esc(r.d.num) + '</span>' + esc(r.d.short) + '</span>' +
      '<span class="tgc-mono text-[12px] shrink-0"><span class="text-ink/50 mr-2">' + esc(word) + '</span>' + v + '%</span></div>' +
      bar(v / 100, r.d.color) + '</li>';
  }).join(''));
});

region('ovIncidents', 'overview', function () {
  var list = S.incidents.slice().sort(function (a, b) {
    var ra = a.status === 'resolved' ? 1 : 0, rb = b.status === 'resolved' ? 1 : 0;
    return ra - rb || b.openedAt - a.openedAt;
  }).slice(0, 4);
  patch($('tgcOvInc'), list.map(function (i) {
    return '<li><button type="button" class="tgc-row" data-inc="' + esc(i.id) + '" data-k="ovinc-' + esc(i.id) + '">' +
      '<span class="min-w-0"><span class="flex items-center gap-2">' + pill(i.sev, SEV_CLS[i.sev]) +
      '<span class="tgc-mono text-[11.5px] text-ink/55">' + esc(i.id) + '</span></span>' +
      '<span class="tgc-row-t">' + esc(i.title) + '</span></span>' +
      '<span class="tgc-row-side">' + pill(i.status, INC_CLS[i.status]) + '<span class="tgc-mono">' + esc(incTime(i)) + '</span></span>' +
      '</button></li>';
  }).join(''));
});

region('ovJobs', 'overview', function () {
  patch($('tgcOvJobs'), TG.state.jobs.slice(0, 4).map(function (j) {
    return '<li><button type="button" class="tgc-row" data-job="' + esc(j.id) + '" data-k="ovjob-' + esc(j.id) + '">' +
      '<span class="min-w-0"><span class="flex items-center gap-2">' + pill(j.mode, MODE_CLS[j.mode] || 'tgc-p-line') +
      '<span class="tgc-mono text-[11.5px] text-ink/55">' + esc(j.id) + '</span></span>' +
      '<span class="tgc-row-t">' + esc((j.domains || []).length + ' domains · ' + (j.cluster || '—')) + '</span></span>' +
      '<span class="tgc-row-side">' + pill(j.status, j.status === 'completed' ? 'tgc-p-ok' : 'tgc-p-bad') +
      '<span class="tgc-mono">' + esc(clock(j.startedAt)) + '</span></span></button></li>';
  }).join(''));
});

// ===================================================================== view 01: observability
// Edge path between two node centres: horizontal S-curves (wide) or vertical ones (compact).
function edgePath(a, b, compact) {
  if (!compact) {
    var x1 = a.x + 82, x2 = b.x - 86, dx = (x2 - x1) * 0.5;
    return 'M' + x1 + ' ' + a.y + ' C' + (x1 + dx) + ' ' + a.y + ' ' + (x2 - dx) + ' ' + b.y + ' ' + x2 + ' ' + b.y;
  }
  var down = b.y > a.y, ax = a.x + Math.sign(b.x - a.x) * 30, bx = b.x + Math.sign(a.x - b.x) * 30;
  var y1 = a.y + (down ? 22 : -22), y2 = b.y + (down ? -26 : 26), dy = (y2 - y1) / 2;
  return 'M' + ax + ' ' + y1 + ' C' + ax + ' ' + (y1 + dy) + ' ' + bx + ' ' + (y2 - dy) + ' ' + bx + ' ' + y2;
}
region('topo', 'obs', function () {
  var compact = mqCompact.matches, svg = $('tgcTopo'), box = compact ? '0 0 400 400' : '0 0 822 380';
  if (svg.getAttribute('viewBox') !== box) { svg.setAttribute('viewBox', box); }
  var pos = function (s) { return compact ? { x: s.cx, y: s.cy } : { x: s.x, y: s.y }; };
  var html = EDGES.map(function (e) {
    var a = svcMap[e[0]], b = svcMap[e[1]], cls = 'nom';
    if (a.breaker === 'OPEN' || b.breaker === 'OPEN') { cls = 'open'; }
    else if (a.breaker === 'HALF-OPEN' || b.breaker === 'HALF-OPEN') { cls = 'half'; }
    else if (statusOf(a) === 'DEGRADED' || statusOf(b) === 'DEGRADED') { cls = 'deg'; }
    return '<path class="tgc-edge tgc-edge-' + cls + '" marker-end="url(#tgcArr-' + cls + ')" d="' + edgePath(pos(a), pos(b), compact) + '"/>';
  }).join('');
  html += services.map(function (s) {
    var st = statusOf(s), sel = s.id === S.selSvc, p = pos(s);
    return '<g class="tgc-node is-' + st.toLowerCase() + (sel ? ' is-sel' : '') + '" data-node="' + esc(s.id) + '" data-k="node-' + esc(s.id) +
      '" tabindex="0" role="button" aria-pressed="' + sel + '" aria-label="' + esc(s.id + ', ' + st) + '" transform="translate(' + (p.x - 82) + ' ' + (p.y - 22) + ')">' +
      '<rect width="164" height="44" rx="8"/><circle class="tgc-node-dot" cx="14" cy="16" r="3.5"/>' +
      '<text class="tgc-node-t" x="24" y="16">' + esc(s.id) + '</text>' +
      '<text class="tgc-node-m" x="14" y="32">' + esc(fmtMs(s.m.p99) + ' · ' + Math.round(s.m.sat) + '% sat') + '</text></g>';
  }).join('');
  patch($('tgcTopoG'), html);
});

region('svcCard', 'obs', function () {
  var s = svcMap[S.selSvc], st = statusOf(s), m = s.m, spiking = !!S.faults[faultKey('spike', s.id)];
  var metric = function (k, v, note, alert) {
    return '<div class="tgc-metric"><span class="tgc-k">' + esc(k) + '</span><span class="tgc-num text-[22px] leading-none' + (alert ? ' text-verm' : '') + '">' +
      esc(v) + '</span><span class="text-[11.5px] text-ink/55">' + esc(note) + '</span></div>';
  };
  patch($('tgcSvcCard'),
    '<div class="flex items-start justify-between gap-3"><div class="min-w-0"><div class="tgc-k">Selected service · ' + esc(s.tier) + '</div>' +
    '<h3 class="tgc-mono text-[15px] font-semibold mt-1 truncate">' + esc(s.id) + '</h3></div>' + pill(st, STATUS_CLS[st]) + '</div>' +
    '<p class="text-[12px] text-ink/60 mt-1">' + esc(s.region + ' · breaker ' + s.breaker) + '</p>' +
    '<div class="grid grid-cols-2 gap-px mt-4 tgc-metrics">' +
    metric('Throughput', fmtInt(m.rps) + ' rps', 'base ' + fmtInt(s.base.rps), false) +
    metric('P99 latency', fmtMs(m.p99), 'base ' + fmtMs(s.base.p99), m.p99 > s.base.p99 * 1.8) +
    metric('Error rate', m.err.toFixed(2) + '%', 'budget 0.10%', m.err > 1) +
    metric('Saturation', Math.round(m.sat) + '%', 'breach at ' + SAT_LIMIT + '%', m.sat > SAT_LIMIT) +
    '</div><div class="mt-4"><div class="flex justify-between items-baseline"><span class="tgc-k">30d SLO error budget</span>' +
    '<span class="tgc-mono text-[12px]">' + s.budget.toFixed(1) + '% left</span></div>' +
    bar(s.budget / 100, s.budget < 25 ? C.inc : (s.budget < 50 ? C.pred : C.ink)) + '</div>' +
    '<button type="button" class="tg-btn tg-btn-ink w-full mt-5" data-act="spike" data-k="spike"' + (spiking || st === 'ISOLATED' ? ' disabled' : '') + '>' +
    (spiking ? 'Latency spike active' : (st === 'ISOLATED' ? 'Isolated by breaker' : 'Test Latency Spike on Service')) + '</button>' +
    '<p class="text-[11px] text-ink/50 mt-2">Injects a simulated fault and opens an incident.</p>');
});

region('waterfall', 'obs', function () {
  var tr = S.trace, total = tr.total;
  setText($('tgcTraceMeta'), 'trace ' + tr.id.slice(0, 16) + '… · captured ' + clock(tr.at) + ' · ' + fmtMs(total));
  var ticks = [0, 0.25, 0.5, 0.75, 1].map(function (f) {
    return '<span style="left:' + (f * 100) + '%">' + esc(Math.round(f * total) + (f === 1 ? ' ms' : '')) + '</span>';
  }).join('');
  var rows = tr.spans.map(function (sp, i) {
    var left = (sp.start / total) * 100, width = Math.max(0.6, (sp.dur / total) * 100), sel = i === S.selSpan;
    var color = sp.skipped ? 'transparent' : (sp.error ? C.inc : (i === 0 ? C.ink : C.obs));
    return '<button type="button" class="tgc-span' + (sel ? ' is-sel' : '') + '" data-span="' + i + '" data-k="span-' + i + '" aria-pressed="' + sel + '">' +
      '<span class="tgc-span-n" style="padding-left:' + (sp.parent < 0 ? 0 : (sp.parent === 0 ? 10 : 20)) + 'px"><b>' + esc(sp.svc) + '</b><small>' + esc(sp.name) + '</small></span>' +
      '<span class="tgc-span-track"><span class="tgc-span-bar' + (sp.skipped ? ' is-skip' : '') + '" style="left:' + left.toFixed(2) + '%;width:' +
      (sp.skipped ? 0 : width).toFixed(2) + '%;background:' + color + '"></span></span>' +
      '<span class="tgc-span-d">' + esc(sp.skipped ? 'not called' : fmtMs(sp.dur)) + '</span></button>';
  }).join('');
  patch($('tgcWaterfall'), '<div class="tgc-span-axis" aria-hidden="true"><span></span><span class="tgc-span-ticks">' + ticks + '</span><span></span></div>' + rows);
});

region('inspector', 'obs', function () {
  var tr = S.trace, sp = tr.spans[S.selSpan] || tr.spans[0], s = svcMap[sp.svc], st = steadyOf(sp.svc);
  var attrs = { 'traceguard.saturation_pct': Math.round(st.sat), 'traceguard.breaker_state': sp.breaker };
  if (sp.kind === 'SERVER') { attrs['rpc.system'] = 'grpc'; attrs['rpc.service'] = sp.svc; attrs['rpc.method'] = sp.name.split('.').pop(); }
  if (sp.svc === 'edge-gateway') { attrs = Object.assign({ 'http.request.method': 'POST', 'http.route': '/api/v1/checkout', 'http.response.status_code': sp.error ? 503 : 200 }, attrs); }
  if (sp.svc === 'payment-db-primary') { attrs = Object.assign({ 'db.system': 'postgresql', 'db.operation.name': 'SELECT', 'db.collection.name': 'payment_intents' }, attrs); }
  var events = [];
  if (sp.breaker === 'OPEN') { events.push({ name: 'circuit_breaker.open', attributes: { 'fast_fail': true } }); }
  if (sp.skipped) { events.push({ name: 'not_called', attributes: { reason: 'upstream breaker open' } }); }
  var doc = {
    schema: 'otlp/v1.2',
    resource: { 'service.name': sp.svc, 'service.namespace': 'traceguard-sim', 'cloud.region': s.region, 'deployment.environment': 'simulated' },
    trace_id: tr.id, span_id: sp.spanId, parent_span_id: sp.parent < 0 ? null : tr.spans[sp.parent].spanId,
    name: sp.name, kind: 'SPAN_KIND_' + sp.kind, start_offset_ms: +sp.start.toFixed(1), duration_ms: +sp.dur.toFixed(1),
    status: sp.error ? { code: 'STATUS_CODE_ERROR', message: sp.breaker === 'OPEN' ? 'circuit breaker open' : 'deadline exceeded' } : { code: 'STATUS_CODE_OK' },
    attributes: attrs, events: events
  };
  setText($('tgcSpanName'), sp.svc + ' · ' + sp.name);
  setText($('tgcSpanJson'), util.json(doc));
});

// ===================================================================== view 02: predictive
region('verdict', 'pred', function () {
  var s = focusSvc(), r = riskOf(s), eta = etaOf(s), H = S.horizon;
  var level = eta === 0 || r >= 0.85 ? ['Critical', 'tgc-p-bad'] : (r >= 0.6 ? ['High', 'tgc-p-warn'] : (r >= 0.3 ? ['Elevated', 'tgc-p-aline'] : ['Low', 'tgc-p-ok']));
  var conf = util.clamp(0.93 - H * 0.0022 - (Object.keys(S.faults).length ? 0.04 : 0), 0.5, 0.99);
  var attr = attribution();
  setText($('tgcSatMeta'), s.id + (S.predFocus ? ' · pinned' : ' · auto (highest risk)'));
  patch($('tgcVerdict'),
    '<div class="flex items-start justify-between gap-3"><div class="min-w-0"><div class="tgc-k">Forecast verdict · +' + H + 'm</div>' +
    '<h3 class="tgc-mono text-[15px] font-semibold mt-1 truncate">' + esc(s.id) + '</h3></div>' + pill(level[0] + ' risk', level[1]) + '</div>' +
    '<div class="grid grid-cols-3 gap-px mt-4 tgc-metrics">' +
    '<div class="tgc-metric"><span class="tgc-k">Risk</span><span class="tgc-num text-[22px] leading-none">' + pct(r) + '</span></div>' +
    '<div class="tgc-metric"><span class="tgc-k">Lead time</span><span class="tgc-num text-[22px] leading-none">' +
    esc(eta == null ? '—' : (eta === 0 ? 'Now' : 'T-' + eta + 'm')) + '</span></div>' +
    '<div class="tgc-metric"><span class="tgc-k">Confidence</span><span class="tgc-num text-[22px] leading-none">' + Math.round(conf * 100) + '%</span></div></div>' +
    '<p class="text-[12px] text-ink/60 mt-3">' + esc(eta == null ? 'No breach projected within the +' + H + 'm horizon.' :
      (eta === 0 ? 'Already past a threshold: act now or isolate.' : 'Projected to cross a threshold in ' + eta + ' min.')) + '</p>' +
    '<div class="tgc-k mt-5 mb-2">Signal attribution</div><ul class="space-y-2.5">' +
    attr.map(function (a) {
      return '<li><div class="flex justify-between text-[12px]"><span class="tgc-mono">' + esc(a.k) + '</span><span class="tgc-mono text-ink/60">' +
        Math.round(a.v * 100) + '%</span></div>' + bar(a.v / 0.7, C.pred) + '</li>';
    }).join('') + '</ul>');
});

region('riskQueue', 'pred', function () {
  var focus = focusSvc().id;
  var rows = services.map(function (s) { return { s: s, r: riskOf(s), eta: etaOf(s) }; })
    .sort(function (a, b) { return b.r - a.r; });
  patch($('tgcRiskQueue'), rows.map(function (x, i) {
    var s = x.s, open = s.breaker === 'OPEN', sig0 = s.signal;
    Object.keys(S.faults).forEach(function (k) { if (effectsOf(S.faults[k])[s.id]) { sig0 = FAULTS[S.faults[k].type].signal; } });
    return '<tr' + (s.id === focus ? ' class="is-sel"' : '') + '><td class="tgc-mono text-ink/45">' + pad2(i + 1) + '</td>' +
      '<td><button type="button" class="tgc-link tgc-mono" data-act="focus" data-svc="' + esc(s.id) + '" data-k="focus-' + esc(s.id) + '">' + esc(s.id) + '</button></td>' +
      '<td><span class="flex items-center gap-2"><span class="w-16">' + bar(x.r, x.r >= 0.6 ? C.inc : C.pred) + '</span><span class="tgc-mono">' + pct(x.r) + '</span></span></td>' +
      '<td class="tgc-mono">' + esc(open ? 'contained' : (x.eta == null ? '—' : (x.eta === 0 ? 'now' : 'T-' + x.eta + 'm'))) + '</td>' +
      '<td class="tgc-mono text-ink/70">' + esc(sig0) + '</td>' +
      '<td>' + pill(s.breaker, s.breaker === 'OPEN' ? 'tgc-p-iso' : (s.breaker === 'HALF-OPEN' ? 'tgc-p-aline' : 'tgc-p-line')) + '</td>' +
      '<td class="text-right">' + (open
        ? '<span class="tgc-mono text-[11px] text-teal2">Isolated</span>'
        : '<button type="button" class="tgc-mini tgc-mini-verm" data-act="isolate" data-svc="' + esc(s.id) + '" data-k="iso-' + esc(s.id) + '">Pre-Emptive Isolate</button>') +
      '</td></tr>';
  }).join(''));
});

// ===================================================================== view 03: distributed
region('regions', 'dist', function () {
  var az = hasFault('az');
  patch($('tgcRegions'), regions.map(function (r) {
    var deg = regionDegraded(r), role = r.role + (deg ? ' · degraded' : (az && r.id === 'us-east-2' ? ' · absorbing' : ''));
    return '<article class="tgc-panel p-4 sm:p-5' + (deg ? ' is-deg' : '') + '">' +
      '<div class="flex items-start justify-between gap-3"><div><div class="tgc-k">Region</div>' +
      '<h3 class="font-display text-[18px] font-semibold mt-0.5">' + esc(r.id) + '</h3></div>' +
      pill(deg ? 'Degraded' : 'Healthy', deg ? 'tgc-p-bad' : 'tgc-p-ok') + '</div>' +
      '<p class="text-[12px] text-ink/60 mt-1">' + esc(role) + '</p>' +
      '<div class="grid grid-cols-2 gap-4 mt-4"><div><div class="tgc-k">Replication lag</div><div class="tgc-num text-[24px] leading-tight' +
      (r.lag > 60 ? ' text-verm' : '') + '">' + Math.round(r.lag) + '<span class="text-[13px] text-ink/50"> ms</span></div></div>' +
      '<div><div class="tgc-k">Traffic split</div><div class="tgc-num text-[24px] leading-tight">' + Math.round(r.share) + '<span class="text-[13px] text-ink/50">%</span></div></div></div>' +
      '<div class="mt-3">' + bar(r.share / 100, deg ? C.inc : C.dist) + '</div></article>';
  }).join(''));
});

region('distStats', 'dist', function () {
  var q = quorum(), casc = cascades(), ob = openBreakers();
  patch($('tgcDistStats'),
    '<span class="tgc-stat"><span class="tgc-k">Quorum</span><b class="tgc-num' + (q < 3 ? ' text-verm' : '') + '">' + q + '/3</b></span>' +
    '<span class="tgc-stat"><span class="tgc-k">Cascades</span><b class="tgc-num' + (casc ? ' text-verm' : '') + '">' + casc + '</b></span>' +
    '<span class="tgc-stat"><span class="tgc-k">Open</span><b class="tgc-num' + (ob ? ' text-teal2' : '') + '">' + ob + '</b></span>');
});

region('breakers', 'dist', function () {
  patch($('tgcBreakers'), services.map(function (s) {
    var st = statusOf(s), fails = Math.round((s.m.err / 100) * s.m.rps * 60);
    var seg = ['CLOSED', 'HALF-OPEN', 'OPEN'].map(function (state) {
      var on = s.breaker === state;
      return '<button type="button" data-breaker="' + esc(s.id) + '" data-state="' + state + '" data-k="br-' + esc(s.id) + '-' + state + '" aria-pressed="' + on + '"' +
        (on ? ' style="background:' + BREAKER_COLOR[state] + ';color:#fff"' : '') + '>' + state + '</button>';
    }).join('');
    return '<tr><td class="tgc-mono font-medium">' + esc(s.id) + '</td><td class="tgc-mono text-ink/60">' + esc(s.region) + '</td>' +
      '<td>' + pill(st, STATUS_CLS[st]) + '</td><td class="tgc-mono">' + s.m.err.toFixed(2) + '%</td>' +
      '<td class="tgc-mono">' + fmtInt(fails) + '/min</td>' +
      '<td><span class="tgc-seg tgc-seg-sm" role="group" aria-label="' + esc('Breaker state for ' + s.id) + '">' + seg + '</span></td>' +
      '<td class="tgc-mono text-ink/55">' + esc(clock(s.breakerAt)) + '</td></tr>';
  }).join(''));
});

region('bpOut', 'dist', function () {
  var p = retryPressure(), L = effLoad(p), risky = L >= 1.5;
  setText($('tgcRetryCapVal'), S.bp.cap + '%');
  setText($('tgcDeadlineVal'), S.bp.deadline + ' ms');
  patch($('tgcBpOut'),
    '<div class="flex items-end justify-between gap-3"><div><div class="tgc-k">Effective load</div>' +
    '<div class="tgc-num text-[30px] leading-none mt-1' + (risky ? ' text-verm' : '') + '">×' + L.toFixed(2) + '</div></div>' +
    '<div class="text-right"><div class="tgc-k mb-1">Storm guard</div>' + pill(risky ? 'High risk' : 'Damped', risky ? 'tgc-p-bad' : 'tgc-p-iso') + '</div></div>' +
    '<p class="text-[11.5px] text-ink/60 mt-3 tgc-mono leading-relaxed">load = 1 + cap × (1 + 6 × retry pressure ' + p.toFixed(2) +
    ') × √(deadline ÷ 250 ms)</p>' +
    '<p class="text-[11.5px] text-ink/60 mt-1">Retry storm amplification in the model: ×' + stormScale().toFixed(2) + ' of default.</p>');
}, true);

// ===================================================================== view 04: incidents
region('incList', 'inc', function () {
  var counts = { all: S.incidents.length, active: 0, mitigated: 0, resolved: 0 };
  S.incidents.forEach(function (i) { counts[i.status]++; });
  patch($('tgcIncFilter'), ['all', 'active', 'mitigated', 'resolved'].map(function (f) {
    return '<button type="button" data-filter="' + f + '" data-k="filter-' + f + '" aria-pressed="' + (S.incFilter === f) + '">' +
      f.charAt(0).toUpperCase() + f.slice(1) + ' <span class="opacity-60">' + counts[f] + '</span></button>';
  }).join(''));
  var list = S.incidents.filter(function (i) { return S.incFilter === 'all' || i.status === S.incFilter; });
  var sel = selectedIncident();
  patch($('tgcIncList'), list.length ? list.map(function (i) {
    return '<li><button type="button" class="tgc-row' + (sel && sel.id === i.id ? ' is-sel' : '') + '" data-inc="' + esc(i.id) + '" data-k="inc-' + esc(i.id) + '" aria-pressed="' + (sel && sel.id === i.id) + '">' +
      '<span class="min-w-0"><span class="flex items-center gap-2">' + pill(i.sev, SEV_CLS[i.sev]) +
      '<span class="tgc-mono text-[11.5px] text-ink/55">' + esc(i.id) + '</span></span>' +
      '<span class="tgc-row-t">' + esc(i.title) + '</span><span class="tgc-mono text-[11px] text-ink/50">' + esc(i.svc) + '</span></span>' +
      '<span class="tgc-row-side">' + pill(i.status, INC_CLS[i.status]) + '<span class="tgc-mono">' + esc(incTime(i)) + '</span></span></button></li>';
  }).join('') : '<li class="px-4 py-8 text-center text-[13px] text-ink/50">No ' + esc(S.incFilter) + ' incidents.</li>');
});

var STAGES = [
  { k: 'obs', n: '01 OBS', color: C.obs, text: 'Anomaly detected' },
  { k: 'ai', n: '02 AI', color: C.pred, text: 'Breach forecast' },
  { k: 'mesh', n: '03 MESH', color: C.dist, text: 'Traffic action' },
  { k: 'ir', n: '04 IR', color: C.inc, text: 'Resolved & sealed' }
];
region('incDetail', 'inc', function () {
  var i = selectedIncident();
  if (!i) { patch($('tgcIncDetail'), '<p class="p-6 text-[13px] text-ink/55">No incident selected.</p>'); return; }
  var f = S.faults[i.key], done = i.status === 'resolved';
  var info = function (k, v) { return '<div><dt class="tgc-k">' + esc(k) + '</dt><dd class="tgc-mono text-[12.5px] mt-1 truncate">' + esc(v) + '</dd></div>'; };
  var btn = function (kind, text, cls, off) {
    return '<button type="button" class="tg-btn ' + cls + '" data-play="' + kind + '" data-k="play-' + kind + '"' + (off ? ' disabled' : '') + '>' + esc(text) + '</button>';
  };
  patch($('tgcIncDetail'),
    '<div class="flex flex-wrap items-center gap-2">' + pill(i.sev, SEV_CLS[i.sev]) + pill(i.status, INC_CLS[i.status]) +
    '<span class="tgc-mono text-[12px] text-ink/55">' + esc(i.id) + '</span></div>' +
    '<h3 class="font-display text-[20px] sm:text-[22px] font-semibold tracking-tight mt-2 leading-snug">' + esc(i.title) + '</h3>' +
    '<dl class="grid grid-cols-2 sm:grid-cols-4 gap-4 mt-4">' + info('Service', i.svc) + info('Opened', clock(i.openedAt)) +
    info('MTTR', i.resolvedAt ? dur(i.resolvedAt - i.openedAt) : 'running ' + dur(Date.now() - i.openedAt)) + info('Top signal', i.signal) + '</dl>' +
    '<div class="mt-5"><div class="tgc-k mb-1.5">Root-cause hypothesis</div><p class="text-[13.5px] leading-relaxed text-ink/80">' + esc(i.hypothesis) + '</p></div>' +
    '<ol class="tgc-timeline mt-5">' + STAGES.map(function (s) {
      var t = i.stages[s.k];
      return '<li class="' + (t ? 'is-done' : '') + '" style="--c:' + s.color + '"><span class="tgc-tl-bar"></span>' +
        '<span class="tgc-mono text-[11px] font-semibold" style="color:' + (t ? s.color : 'rgba(20,20,19,.4)') + '">' + s.n + '</span>' +
        '<span class="text-[12px]">' + esc(s.text) + '</span><span class="tgc-mono text-[11px] text-ink/50">' + esc(t ? clock(t) : 'pending') + '</span></li>';
    }).join('') + '</ol>' +
    '<div class="mt-5 pt-4 border-t border-ink/10"><div class="flex flex-wrap items-center justify-between gap-2 mb-3"><span class="tgc-k">Playbooks</span>' +
    '<span class="tg-pill tgc-p-aline">Simulated actions</span></div><div class="flex flex-wrap gap-2">' +
    btn('drain', 'Drain Canary', 'tg-btn-ghost', done || !f || i.drained) +
    btn('rollback', 'Rollback Commit', 'tg-btn-ghost', done || !f) +
    btn('resolve', 'Resolve & Seal Evidence', 'tg-btn-verm', done) + '</div>' +
    '<p class="text-[11.5px] text-ink/50 mt-2">Playbooks only change this page’s simulation; no cluster is touched.</p></div>');
});

function packetDoc(i) {
  return {
    packet: 'postmortem-evidence', simulated: true,
    incident: { id: i.id, title: i.title, severity: i.sev, status: i.status, service: i.svc,
      opened_at: new Date(i.openedAt).toISOString(), mitigated_at: i.mitigatedAt ? new Date(i.mitigatedAt).toISOString() : null,
      resolved_at: i.resolvedAt ? new Date(i.resolvedAt).toISOString() : null,
      mttr_s: i.resolvedAt ? Math.round((i.resolvedAt - i.openedAt) / 1000) : null },
    hypothesis: i.hypothesis,
    timeline: STAGES.map(function (s) { return { stage: s.n, event: s.text, at: i.stages[s.k] ? new Date(i.stages[s.k]).toISOString() : null }; }),
    evidence: i.evidence.map(function (e) { return e.kind + ':' + e.ref; }),
    actions: i.actions.map(function (a) { return { action: a.name, at: new Date(a.at).toISOString(), simulated: true }; }),
    note: 'Generated from simulated telemetry in the TraceGuard console. Not a real incident.'
  };
}
function packetText(i) {
  var d = packetDoc(i);
  if (S.fmt === 'json') { return util.json(d); }
  var x = d.incident;
  return [
    '# Postmortem · ' + x.id + ' (simulated)', '',
    '**' + x.title + '**', '',
    '- Severity: ' + x.severity + ' · Status: ' + x.status + ' · Service: `' + x.service + '`',
    '- Opened: ' + x.opened_at,
    '- MTTR: ' + (x.mttr_s != null ? dur(x.mttr_s * 1000) : 'still open'), '',
    '## Root-cause hypothesis', d.hypothesis, '',
    '## Timeline',
    d.timeline.map(function (t) { return '- ' + t.stage + ' · ' + t.event + ' · ' + (t.at || 'pending'); }).join('\n'), '',
    '## Evidence',
    d.evidence.map(function (e) { return '- `' + e + '`'; }).join('\n'), '',
    '## Actions (simulated)',
    d.actions.length ? d.actions.map(function (a) { return '- ' + a.action + ' · ' + a.at; }).join('\n') : '- none yet', '',
    '> ' + d.note
  ].join('\n');
}
region('packet', 'inc', function () {
  var i = selectedIncident();
  root.querySelectorAll('#tgcPacketFmt [data-fmt]').forEach(function (b) { b.setAttribute('aria-pressed', String(b.getAttribute('data-fmt') === S.fmt)); });
  setText($('tgcPacketName'), i ? 'postmortem-' + i.id + (S.fmt === 'json' ? '.json' : '.md') : '—');
  setText($('tgcPacket'), i ? packetText(i) : '');
});

// ===================================================================== view 05: backend jobs
var HEALTH = { up: ['Healthy', 'tgc-p-iso'], down: ['Unreachable', 'tgc-p-bad'], simulated: ['Simulated', 'tgc-p-aline'], unknown: ['Not checked', 'tgc-p-dline'], none: ['No backend', 'tgc-p-dline'] };
region('jobsBanner', 'jobs', function () {
  var hs = HEALTH[TG.state.health] || HEALTH.unknown, badge = $('tgcHealth');
  setText($('tgcApiUrl'), TG.api.configured() ? TG.api.url() + '  (proposed contract)' : 'No backend configured: simulated dry runs only');
  setText(badge, hs[0]);
  badge.className = 'tg-pill ' + hs[1];
  var dry = $('tgcDryRun');
  dry.disabled = S.dryRunning;
  setText(dry.querySelector('span'), S.dryRunning ? 'Running…' : 'Run Dry-Run Pass');
  setText($('tgcCurl'), S.curl);
}, true);

region('jobsTable', 'jobs', function () {
  var jobs = TG.state.jobs;
  if (!S.jobSel || !jobs.some(function (j) { return j.id === S.jobSel; })) { S.jobSel = jobs[0] ? jobs[0].id : null; }
  setText($('tgcJobCount'), jobs.length + (jobs.length === 1 ? ' job' : ' jobs'));
  patch($('tgcJobsTable'), jobs.map(function (j) {
    var sel = j.id === S.jobSel;
    return '<tr class="tgc-click' + (sel ? ' is-sel' : '') + '"><td><button type="button" class="tgc-link tgc-mono" data-job="' + esc(j.id) + '" data-k="job-' + esc(j.id) + '" aria-pressed="' + sel + '">' + esc(j.id) + '</button></td>' +
      '<td>' + pill(j.mode, MODE_CLS[j.mode] || 'tgc-p-line') + '</td>' +
      '<td>' + pill(j.status, j.status === 'completed' ? 'tgc-p-ok' : 'tgc-p-bad') + '</td>' +
      '<td class="tgc-mono">' + esc(j.http == null ? '—' : j.http) + '</td>' +
      '<td><span class="flex gap-1">' + TG.domains.map(function (d) {
        var on = (j.domains || []).indexOf(d.key) >= 0;
        return '<span class="tgc-ddot" title="' + esc(d.short) + '" style="background:' + (on ? d.color : 'transparent') + ';border-color:' + d.color + '"></span>';
      }).join('') + '</span></td>' +
      '<td class="tgc-mono text-ink/70">' + esc(j.cluster || '—') + '</td>' +
      '<td class="tgc-mono text-ink/70">' + esc(clock(j.startedAt)) + '</td>' +
      '<td class="tgc-mono">' + esc(fmtMs(j.durationMs || 0)) + '</td>' +
      '<td class="tgc-mono text-ink/55 tgc-trunc">' + esc(j.endpoint || '—') + '</td></tr>';
  }).join(''));
  var job = jobs.filter(function (j) { return j.id === S.jobSel; })[0];
  setText($('tgcJobJsonName'), job ? job.id + '.json' : '—');
  setText($('tgcJobJson'), job ? util.json(job.response || {}) : '');
});

// ===================================================================== region groups
var ALL_REGIONS = Object.keys(R);
var TICK_REGIONS = ['kpis', 'latLegend', 'readiness', 'ovIncidents', 'topo', 'svcCard', 'verdict', 'riskQueue',
  'regions', 'distStats', 'breakers', 'bpOut', 'incList', 'incDetail'];
var INCIDENT_REGIONS = ['nav', 'kpis', 'chaos', 'readiness', 'ovIncidents', 'incList', 'incDetail', 'packet'];

// ===================================================================== view switching, drawer, open/close
var openState = false, prevFocus = null, tickTimer = 0;
function isOpen() { return openState; }

function setView(v) {
  if (!VIEWS[v]) { v = 'overview'; }
  S.view = v;
  Object.keys(VIEWS).forEach(function (k) { $(VIEWS[k].el).hidden = k !== v; });
  charts.forEach(function (c) { c.dirty = true; c.shift = 0; });
  $('tgcMain').scrollTop = 0;
  setDrawer(false);
  invalidate(ALL_REGIONS);
  TG.bus.emit('console:view', { view: v });
}

function setDrawer(open) {
  if (S.drawer === open) { syncInert(); return; }
  S.drawer = open;
  root.classList.toggle('tgc-drawer-open', open);
  $('tgcToggle').setAttribute('aria-expanded', String(open));
  syncInert();
  if (open) {
    var cur = root.querySelector('#tgcNavList [aria-current="page"]');
    if (cur) { cur.focus({ preventScroll: true }); }
  }
}
// Off-canvas rail on mobile is inert while closed so it is skipped by Tab and screen readers.
function syncInert() {
  var nav = $('tgcNav');
  if (mqDesktop.matches || S.drawer) { nav.removeAttribute('inert'); } else { nav.setAttribute('inert', ''); }
}

function startTick() { if (!tickTimer && S.live && openState) { tickTimer = setInterval(function () { if (!document.hidden) { step(); } }, TICK_MS); } }
function stopTick() { if (tickTimer) { clearInterval(tickTimer); tickTimer = 0; } }

function open(view) {
  if (!openState) {
    openState = true;
    prevFocus = document.activeElement;
    root.classList.remove('hidden');
    root.setAttribute('aria-hidden', 'false');
    document.documentElement.classList.add('tg-console-open');
    TG.loop.suspend('console');
    requestAnimationFrame(function () { root.classList.add('tgc-in'); });
    syncInert();
    S.curl = TG.api.curl();
    startTick();
    setView(view);
    try { root.focus({ preventScroll: true }); } catch (e) { /* older browsers */ }
    TG.bus.emit('console:open', { view: S.view });
  } else {
    setView(view);
  }
}

function close() {
  if (!openState) { return; }
  openState = false;
  stopTick();
  setDrawer(false);
  root.classList.remove('tgc-in');
  root.classList.add('hidden');
  root.setAttribute('aria-hidden', 'true');
  document.documentElement.classList.remove('tg-console-open');
  TG.loop.resume('console');
  if (prevFocus && prevFocus.focus && document.contains(prevFocus)) { try { prevFocus.focus({ preventScroll: true }); } catch (e) { /* ignore */ } }
  TG.bus.emit('console:close', {});
}

// ===================================================================== backend bridge actions
function ping() {
  var b = $('tgcPing');
  b.disabled = true;
  TG.api.ping().then(function (r) {
    b.disabled = false;
    if (r.ok) { TG.toast('Health ping OK · HTTP ' + r.status + ' in ' + r.ms + ' ms', 'ok'); }
    else { TG.toast('Health ping failed: ' + (r.error || 'no response'), 'err'); }
  });
}

function dryRun() {
  if (S.dryRunning) { return; }
  S.dryRunning = true;
  invalidate(['jobsBanner']);
  var body = TG.api.buildBody(null, TG.state.clusterId), t0 = Date.now();
  TG.api.simulate(body).then(function (r) {
    var job = { id: r.json.job_id, mode: 'SIMULATED', status: 'completed', http: r.status, domains: body.domains, cluster: body.cluster_id,
      startedAt: t0, durationMs: r.ms, endpoint: '(simulated: no request sent)', response: r.json };
    S.dryRunning = false;
    S.jobSel = job.id;
    TG.jobs.add(job);
    TG.bus.emit('work:completed', job);
    invalidate(['jobsBanner']);
    TG.toast('Dry-run pass completed · ' + job.id + ' (simulated, no backend contacted)', 'ok');
  });
}

function copy(text, what) {
  var ok = util.copy(text);
  TG.toast(ok ? what + ' copied to the clipboard' : 'Copy failed: select the text and copy it manually', ok ? 'ok' : 'err');
}

// ===================================================================== event wiring (bound once)
var CLICK = {
  live: function () {
    S.live = !S.live;
    if (S.live) { startTick(); } else { stopTick(); }
    invalidate(['bar']);
    TG.toast(S.live ? 'Telemetry stream LIVE (simulated)' : 'Telemetry stream paused', 'info');
  },
  close: close,
  drawer: function () { setDrawer(!S.drawer); },
  'drawer-close': function () { setDrawer(false); },
  'fault-random': function () { inject(['db', 'retry', 'az'][Math.floor(Math.random() * 3)]); },
  spike: function () { inject('spike', S.selSvc); },
  resample: function () { newTrace(); invalidate(['waterfall', 'inspector']); TG.toast('Sampled a new exemplar trace', 'info'); },
  isolate: function (el) {
    var id = el.getAttribute('data-svc');
    setBreaker(id, 'OPEN', true);
    TG.toast('Pre-emptive isolate: breaker OPEN on ' + id + ' across mesh and topology (simulated)', 'ok');
  },
  focus: function (el) {
    var id = el.getAttribute('data-svc');
    S.predFocus = S.predFocus === id ? null : id;
    satChart.dirty = true;
    invalidate(['verdict', 'riskQueue']);
  },
  ping: ping,
  dryrun: dryRun,
  'copy-curl': function () { copy(S.curl, 'cURL command'); },
  'copy-report': function () { var i = selectedIncident(); if (i) { copy(packetText(i), 'Postmortem report'); } }
};

util.on(root, 'click', function (e) {
  var t = e.target;
  if (!t || !t.closest) { return; }
  var el;
  if ((el = t.closest('[data-act]'))) { var fn = CLICK[el.getAttribute('data-act')]; if (fn) { fn(el); } return; }
  if ((el = t.closest('[data-view]'))) { setView(el.getAttribute('data-view')); return; }
  if ((el = t.closest('[data-fault]'))) {
    var type = el.getAttribute('data-fault');
    if (type === 'restore') {
      restoreBaseline();
      S.chaosNote = null;
      afterChange();
      TG.toast('Nominal restored: faults cleared, breakers closed (simulated)', 'ok');
    } else { inject(type); }
    return;
  }
  if ((el = t.closest('[data-range]'))) {
    S.range = el.getAttribute('data-range');
    latChart.dirty = true;
    invalidate(['bar', 'latLegend']);
    return;
  }
  if ((el = t.closest('[data-node]'))) { selectNode(el.getAttribute('data-node')); return; }
  if ((el = t.closest('[data-span]'))) {
    S.selSpan = +el.getAttribute('data-span');
    S.selSvc = S.trace.spans[S.selSpan].svc;
    invalidate(['waterfall', 'inspector', 'topo', 'svcCard']);
    return;
  }
  if ((el = t.closest('[data-h]'))) {
    S.horizon = +el.getAttribute('data-h');
    root.querySelectorAll('#tgcHorizon [data-h]').forEach(function (b) { b.setAttribute('aria-pressed', String(b === el)); });
    satChart.dirty = true;
    invalidate(['verdict', 'riskQueue', 'kpis']);
    return;
  }
  if ((el = t.closest('[data-breaker]'))) { setBreaker(el.getAttribute('data-breaker'), el.getAttribute('data-state')); return; }
  if ((el = t.closest('[data-filter]'))) { S.incFilter = el.getAttribute('data-filter'); invalidate(['incList']); return; }
  if ((el = t.closest('[data-inc]'))) {
    S.incSel = el.getAttribute('data-inc');
    if (S.view !== 'inc') { setView('inc'); } else { invalidate(['incList', 'incDetail', 'packet']); }
    return;
  }
  if ((el = t.closest('[data-play]'))) { playbook(el.getAttribute('data-play')); return; }
  if ((el = t.closest('[data-fmt]'))) { S.fmt = el.getAttribute('data-fmt'); invalidate(['packet']); return; }
  if ((el = t.closest('[data-job]'))) {
    S.jobSel = el.getAttribute('data-job');
    if (S.view !== 'jobs') { setView('jobs'); } else { invalidate(['jobsTable']); }
  }
});

function selectNode(id) {
  if (!svcMap[id]) { return; }
  S.selSvc = id;
  var idx = S.trace.spans.map(function (s) { return s.svc; }).indexOf(id);
  if (idx >= 0) { S.selSpan = idx; }
  invalidate(['topo', 'svcCard', 'waterfall', 'inspector']);
}

// SVG nodes are role="button": Enter / Space select them.
util.on($('tgcTopo'), 'keydown', function (e) {
  if (e.key !== 'Enter' && e.key !== ' ') { return; }
  var g = e.target.closest && e.target.closest('[data-node]');
  if (g) { e.preventDefault(); selectNode(g.getAttribute('data-node')); }
});

util.on(document, 'keydown', function (e) {
  if (e.key === 'Escape' && openState && S.drawer && !TG.modal.isOpen()) {
    setDrawer(false);
    $('tgcToggle').focus({ preventScroll: true });
  }
});

// Sliders: readouts update while dragging (bpOut is a "free" region); the model reacts on the next step.
function onSlider(e) {
  if (e.target.id === 'tgcRetryCap') { S.bp.cap = +e.target.value; }
  if (e.target.id === 'tgcDeadline') { S.bp.deadline = +e.target.value; }
  invalidate(['bpOut', 'riskQueue']);
}
util.on($('tgcRetryCap'), 'input', onSlider);
util.on($('tgcDeadline'), 'input', onSlider);

util.on(root, 'pointerdown', function () { holding = true; });
function release() { if (holding) { holding = false; schedule(); } }
util.on(window, 'pointerup', release);
util.on(window, 'pointercancel', release);
if (mqDesktop.addEventListener) {
  mqDesktop.addEventListener('change', syncInert);
  mqCompact.addEventListener('change', function () { invalidate(['topo']); });
}

TG.bus.on('state:changed', function () { S.curl = TG.api.curl(); invalidate(['rail', 'bar', 'jobsBanner', 'ovJobs']); });
TG.bus.on('health:changed', function () { invalidate(['jobsBanner']); });
TG.bus.on('jobs:changed', function () { invalidate(['nav', 'ovJobs', 'jobsTable']); });

// ===================================================================== init + public API
newTrace();
ALL_REGIONS.forEach(function (n) { dirty[n] = 1; });
TG.consoleApp = { open: open, close: close, isOpen: isOpen, view: function () { return openState ? S.view : null; } };
})();
