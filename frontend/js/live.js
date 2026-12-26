/* ===== 47-live.js ===== */
(function () {
'use strict';
// 06 · Live TraceGuard (#tgcViewLive): REAL data from the TraceGuard API (traceguard/serve) and
// the incident agent (traceguard/agent/service.py). Unlike the rest of the console, nothing here
// is simulated: an unreachable service leaves its panels empty with the reason shown.
//
// Calls (all relative to a base URL, see TG.api.base() and TG.agent.base() in 00-core.js):
//   API    GET /predict  GET /health  GET /history
//   agent  GET /incidents  GET /incidents/{id}  GET /approvals?status=pending  GET /tasks?status=open
//          POST /approvals/{id}/approve|reject  POST /tasks/{id}/done   (operator actions)
// Every call has a timeout and an X-Request-ID header (find it in the service's JSON logs). Reads
// retry with exponential backoff and jitter; after repeated failures a per-service circuit
// breaker pauses calls for a short while. Decisions are never retried: the agent rejects a
// repeated decision (409), so a double click cannot run an action twice.

var util = TG.util;
var esc = util.esc;
var view = document.getElementById('tgcViewLive');
if (!view) { return; }
function $(id) { return document.getElementById(id); }

var POLL_MS = 5000;
var HISTORY_POINTS = 120;            // risk-ratio points kept for the chart (10 s windows)
var READ_TIMEOUT_MS = 5000;
var WRITE_TIMEOUT_MS = 10000;
var READ_RETRIES = 2;                // so up to 3 attempts per read
var BREAKER_FAILS = 3;               // consecutive failed reads before the breaker opens
var BREAKER_OPEN_MS = 15000;

// ===================================================================== HTTP client
var breakers = {};                   // base URL -> { fails, openUntil }
function breakerOf(base) { return breakers[base] || (breakers[base] = { fails: 0, openUntil: 0 }); }
function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
function backoff(attempt) { return Math.round(400 * Math.pow(2, attempt) * util.rand(0.5, 1.5)); }

function once(url, method, body, timeoutMs) {
  var requestId = util.hex(32);
  var headers = { Accept: 'application/json', 'X-Request-ID': requestId };
  if (body !== undefined) { headers['Content-Type'] = 'application/json'; }
  if (TG.state.token) { headers.Authorization = 'Bearer ' + TG.state.token; }
  var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
  var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, timeoutMs) : null;
  var opts = { method: method, headers: headers, cache: 'no-store', credentials: 'same-origin' };
  if (body !== undefined) { opts.body = JSON.stringify(body); }
  if (ctrl) { opts.signal = ctrl.signal; }
  return fetch(url, opts).then(function (res) {
    if (timer) { clearTimeout(timer); }
    return res.text().then(function (text) {
      var json = null;
      try { json = text ? JSON.parse(text) : null; } catch (e) { json = null; }
      var detail = json && typeof json.detail === 'string' ? json.detail : '';
      var error = res.ok ? null
        : res.status === 401 ? 'Sign-in required (401)'
          : res.status === 403 ? 'Your role does not allow this (403)'
            : 'HTTP ' + res.status + (detail ? ': ' + detail : '');
      if (res.ok && json === null && text) { error = 'The answer is not JSON (wrong URL?)'; }
      return { ok: res.ok && !error, status: res.status, json: json, error: error, requestId: requestId };
    });
  }, function (err) {
    if (timer) { clearTimeout(timer); }
    var timedOut = err && err.name === 'AbortError';
    return { ok: false, status: null, json: null, requestId: requestId,
      error: timedOut ? 'No answer within ' + (timeoutMs / 1000) + ' s'
        : 'Unreachable (service down, wrong URL, or CORS does not allow this page)' };
  });
}

// Worth retrying: no answer at all, or a server-side 5xx (except 501). A 503 "warming up" answer
// from /predict is returned as is (allow), since it is an expected state, not a failure.
function transient(r) { return r.status === null || (r.status >= 500 && r.status !== 501); }

function read(base, path, allow) {
  var b = breakerOf(base), now = Date.now();
  if (b.openUntil > now) {
    return Promise.resolve({ ok: false, status: null, json: null, requestId: '', breaker: true,
      error: 'Paused after repeated failures; retrying in ' + Math.ceil((b.openUntil - now) / 1000) + ' s' });
  }
  function attempt(n) {
    return once(base + path, 'GET', undefined, READ_TIMEOUT_MS).then(function (r) {
      if (allow && allow.indexOf(r.status) >= 0) { r.ok = true; r.allowed = true; }
      if (!r.ok && transient(r) && n < READ_RETRIES) { return sleep(backoff(n)).then(function () { return attempt(n + 1); }); }
      return r;
    });
  }
  return attempt(0).then(function (r) {
    if (r.ok || !transient(r)) { b.fails = 0; }
    else if (++b.fails >= BREAKER_FAILS) { b.openUntil = Date.now() + BREAKER_OPEN_MS; b.fails = 0; }
    return r;
  });
}

function write(base, path, body) { return once(base + path, 'POST', body || {}, WRITE_TIMEOUT_MS); }

// ===================================================================== state
var L = {
  api: { state: 'idle', base: '', predict: null, health: null, history: [], error: '', requestId: '', at: 0 },
  agent: { state: 'idle', base: '', incidents: [], approvals: [], tasks: [], error: '', requestId: '', at: 0 },
  sel: null,                 // selected incident id
  detail: null,              // GET /incidents/{id} for the selected incident
  detailErr: '',
  busy: {},                  // 'approval:12' / 'task:3' -> true while a decision is in flight
  timer: 0,
  inFlight: false,
  historyLoadedFor: ''
};

function visible() { return TG.consoleApp && TG.consoleApp.view && TG.consoleApp.view() === 'live' && !document.hidden; }

// ===================================================================== polling
function pollApi() {
  var base = TG.api.base();
  if (!base) { L.api = { state: 'none', base: '', predict: null, health: null, history: [], error: '', requestId: '', at: 0 }; return Promise.resolve(); }
  if (base !== L.api.base) { L.api.history = []; L.historyLoadedFor = ''; }
  L.api.base = base;
  var needHistory = L.historyLoadedFor !== base;
  return Promise.all([
    read(base, '/predict', [503]),
    read(base, '/health'),
    needHistory ? read(base, '/history') : Promise.resolve(null)
  ]).then(function (rs) {
    var p = rs[0], h = rs[1], hist = rs[2];
    L.api.at = Date.now();
    L.api.health = h.ok ? h.json : null;
    if (hist && hist.ok && hist.json && Array.isArray(hist.json.items)) {
      L.api.history = hist.json.items.map(point).filter(Boolean).slice(-HISTORY_POINTS);
      L.historyLoadedFor = base;
    }
    if (p.ok && p.allowed) {
      L.api.state = 'warming';
      L.api.predict = null;
      L.api.error = (p.json && typeof p.json.detail === 'string') ? p.json.detail : 'The model is warming up (it needs a few minutes of live windows).';
      L.api.requestId = p.requestId;
    } else if (p.ok && p.json) {
      L.api.state = 'ok';
      L.api.predict = p.json;
      L.api.error = '';
      var pt = point(p.json), last = L.api.history[L.api.history.length - 1];
      if (pt && (!last || pt.t > last.t)) { L.api.history.push(pt); if (L.api.history.length > HISTORY_POINTS) { L.api.history.shift(); } }
    } else {
      L.api.state = 'down';
      L.api.predict = null;
      L.api.error = p.error || 'No prediction';
      L.api.requestId = p.requestId;
    }
  });
}

function point(p) {
  if (!p || typeof p.window_start !== 'number' || typeof p.risk_ratio !== 'number' || !isFinite(p.risk_ratio)) { return null; }
  return { t: p.window_start, r: p.risk_ratio, alert: !!p.alert };
}

function pollAgent() {
  var base = TG.agent.base();
  if (!base) { L.agent = { state: 'none', base: '', incidents: [], approvals: [], tasks: [], error: '', requestId: '', at: 0 }; return Promise.resolve(); }
  L.agent.base = base;
  return Promise.all([
    read(base, '/incidents?limit=20'),
    read(base, '/approvals?status=pending'),
    read(base, '/tasks?status=open')
  ]).then(function (rs) {
    var inc = rs[0], ap = rs[1], tk = rs[2];
    L.agent.at = Date.now();
    var bad = [inc, ap, tk].filter(function (r) { return !r.ok; })[0];
    if (bad) {
      L.agent.state = 'down';
      L.agent.error = bad.error;
      L.agent.requestId = bad.requestId;
      return;
    }
    L.agent.state = 'ok';
    L.agent.error = '';
    L.agent.incidents = Array.isArray(inc.json) ? inc.json : [];
    L.agent.approvals = Array.isArray(ap.json) ? ap.json : [];
    L.agent.tasks = Array.isArray(tk.json) ? tk.json : [];
    if (!L.sel && L.agent.incidents.length) { L.sel = L.agent.incidents[0].id; }
    if (L.sel) { return loadDetail(L.sel); }
  });
}

function loadDetail(id) {
  var base = TG.agent.base();
  if (!base) { return Promise.resolve(); }
  return read(base, '/incidents/' + encodeURIComponent(id)).then(function (r) {
    if (L.sel !== id) { return; }
    L.detail = r.ok ? r.json : null;
    L.detailErr = r.ok ? '' : r.error;
  });
}

// One poll at a time. A request made while one is running (a saved URL, Refresh, an action) is
// not dropped: it runs right after, so the change shows without waiting for the next tick.
function poll() {
  if (L.inFlight) { L.again = true; return L.current; }
  L.inFlight = true;
  L.again = false;
  render();
  function done() {
    L.inFlight = false;
    render();
    TG.bus.emit('live:changed', { api: L.api.state, agent: L.agent.state });
    return L.again ? poll() : undefined;
  }
  L.current = Promise.all([pollApi(), pollAgent()]).then(done, done);
  return L.current;
}

function start() {
  if (L.timer || !visible()) { return; }
  poll();
  L.timer = setInterval(function () { if (visible()) { poll(); } else { stop(); } }, POLL_MS);
}
function stop() { if (L.timer) { clearInterval(L.timer); L.timer = 0; } }

// ===================================================================== formatting
function pill(text, cls) { return '<span class="tg-pill ' + cls + '">' + esc(text) + '</span>'; }
function num(v, digits) { return typeof v === 'number' && isFinite(v) ? v.toFixed(digits) : '–'; }
function ms(v) { return typeof v === 'number' && isFinite(v) ? (v >= 1000 ? (v / 1000).toFixed(2) + ' s' : (v >= 10 ? Math.round(v) : v.toFixed(1)) + ' ms') : '–'; }
function pct(v) {
  if (typeof v !== 'number' || !isFinite(v)) { return '–'; }
  if (v > 0 && v < 0.0001) { return '<0.01%'; }
  return (v * 100).toFixed(v < 0.01 ? 2 : 1) + '%';
}
function when(sec) { return typeof sec === 'number' ? new Date(sec * 1000).toLocaleTimeString('en-GB', { hour12: false }) : '–'; }
function ago(t) { if (!t) { return ''; } var s = Math.round((Date.now() - t) / 1000); return s < 2 ? 'just now' : s + ' s ago'; }
function patch(el, html) { if (el && el._lvHtml !== html) { el.innerHTML = html; el._lvHtml = html; } }
function reqNote(id) { return id ? ' <span class="tgc-mono opacity-70">(request ' + esc(id.slice(0, 12)) + '…)</span>' : ''; }
function planner(p, short) {
  if (p === 'llm') { return pill(short ? 'LLM (Claude)' : 'LLM planner (Claude)', 'tgc-p-obs'); }
  if (p === 'deterministic') { return pill(short ? 'Deterministic' : 'Deterministic planner · no LLM', 'tgc-p-line'); }
  return p ? pill(p, 'tgc-p-line') : '–';
}
var STATE_PILL = {
  ok: ['Connected', 'tgc-p-iso'], warming: ['Warming up', 'tgc-p-warn'], down: ['Unreachable', 'tgc-p-bad'],
  none: ['Not configured', 'tgc-p-dline'], idle: ['Not checked yet', 'tgc-p-dline']
};
function statePill(s) { var p = STATE_PILL[s] || STATE_PILL.idle; return pill(p[0], p[1]); }

// ===================================================================== rendering
function render() {
  if (!view || view.hidden) { renderBadge(); return; }
  renderConnection();
  renderKpis();
  renderSpark();
  renderSuspects();
  renderServices();
  renderIncidents();
  renderBrief();
  renderApprovals();
  renderTasks();
  renderBadge();
}

function renderBadge() {
  var b = $('tgcLiveBadge');
  if (!b) { return; }
  var on = L.api.state === 'ok' || L.api.state === 'warming' || L.agent.state === 'ok';
  var text = on ? 'live' : 'off';
  if (b.textContent !== text) { b.textContent = text; }
  b.classList.toggle('is-live', on);
}

function renderConnection() {
  var apiBase = TG.api.base();
  var apiText = apiBase || 'No API configured: set it in Backend bridge';
  if ($('tgcLvApiBase').textContent !== apiText) { $('tgcLvApiBase').textContent = apiText; }
  patch($('tgcLvApiState'), statePill(L.inFlight && L.api.state === 'idle' ? 'idle' : L.api.state) +
    (L.api.at ? ' <span class="tgc-mono text-[10.5px] text-ivory/45">' + esc(ago(L.api.at)) + '</span>' : ''));
  var input = $('tgcLvAgentInput');
  if (document.activeElement !== input && !input._lvDirty) { input.value = TG.agent.base(); }
  patch($('tgcLvAgentState'), statePill(L.agent.state));
  var errs = [];
  if (L.api.state === 'down') { errs.push('API: ' + esc(L.api.error) + reqNote(L.api.requestId)); }
  if (L.api.state === 'warming') { errs.push('API: ' + esc(L.api.error)); }
  if (L.agent.state === 'down') { errs.push('Agent: ' + esc(L.agent.error) + reqNote(L.agent.requestId)); }
  if (!input._lvErr) { patch($('tgcLvAgentErr'), errs.join('<br>')); }
}

function kpi(eyebrow, value, sub, color, alert) {
  return '<div class="tgc-kpi" style="--acc:' + color + '"><div class="tgc-k">' + esc(eyebrow) + '</div>' +
    '<div class="font-display font-semibold text-[24px] sm:text-[28px] tracking-tight mt-2' + (alert ? ' text-verm' : '') + '">' + esc(value) + '</div>' +
    '<div class="text-[11.5px] text-ink/55 mt-1">' + sub + '</div></div>';
}

function renderKpis() {
  var p = L.api.predict;
  if (!p) {
    patch($('tgcLvKpis'), '<div class="tgc-panel col-span-2 xl:col-span-4 tgc-lv-empty">' +
      (L.api.state === 'none' ? 'No API configured, so there is no live prediction.'
        : L.api.state === 'warming' ? 'The API is up, but the model has not produced a prediction yet.'
          : L.api.state === 'down' ? 'The API did not answer, so there is no live prediction.'
            : 'Waiting for the first answer from the API…') + '</div>');
    return;
  }
  var eta = typeof p.estimated_seconds_to_failure === 'number' ? Math.round(p.estimated_seconds_to_failure) + ' s' : 'none';
  patch($('tgcLvKpis'), [
    kpi('Failure probability · next ' + (p.horizon_s || 60) + ' s', pct(p.failure_probability),
      'alert threshold ' + esc(pct(p.threshold)), '#D97706', !!p.alert),
    kpi('Risk ratio', num(p.risk_ratio, 2),
      (p.alert ? pill('ALERT', 'tgc-p-bad') : pill('below threshold', 'tgc-p-ok')) + (p.incident_id ? ' ' + esc(p.incident_id) : ''), '#C43D2B', !!p.alert),
    kpi('Frontend p99', ms(p.frontend_p99_ms),
      'errors ' + esc(pct(p.frontend_error_rate)) + ' · ' + esc(num(p.frontend_rps, 1)) + ' req/s' + (p.slo_breach_now ? ' · ' + pill('SLO breached now', 'tgc-p-bad') : ''), '#2563EB', !!p.slo_breach_now),
    kpi('Model', p.mode === 'fallback' ? 'fallback' : 'model',
      esc((p.model_version || '').slice(0, 12)) + ' · window ' + esc(when(p.window_start)) + ' · est. time to failure ' + esc(eta), '#0D9488', p.mode === 'fallback')
  ].join(''));
}

function renderSpark() {
  var h = L.api.history;
  setMeta($('tgcLvRiskMeta'), h.length ? h.length + ' windows · last ' + when(h[h.length - 1].t) : '');
  if (h.length < 2) {
    patch($('tgcLvSpark'), '<p class="tgc-lv-empty px-0">' + (L.api.state === 'ok' || L.api.state === 'warming' ? 'Not enough windows yet.' : 'No data from the API.') + '</p>');
    return;
  }
  var W = 600, H = 120, pad = 6;
  var max = Math.max(1.4, h.reduce(function (a, p) { return Math.max(a, p.r); }, 0) * 1.1);
  var t0 = h[0].t, t1 = h[h.length - 1].t, span = Math.max(1, t1 - t0);
  function x(t) { return pad + (W - 2 * pad) * (t - t0) / span; }
  function y(r) { return H - pad - (H - 2 * pad) * Math.min(r, max) / max; }
  var line = h.map(function (p, i) { return (i ? 'L' : 'M') + x(p.t).toFixed(1) + ' ' + y(p.r).toFixed(1); }).join(' ');
  var dots = h.filter(function (p) { return p.alert; }).map(function (p) {
    return '<circle cx="' + x(p.t).toFixed(1) + '" cy="' + y(p.r).toFixed(1) + '" r="2.6" fill="#C43D2B"/>';
  }).join('');
  var last = h[h.length - 1];
  patch($('tgcLvSpark'),
    '<svg class="tgc-lv-spark" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none" role="img" aria-label="Live risk ratio over the last ' + h.length + ' windows; latest ' + esc(num(last.r, 2)) + '">' +
    '<line x1="0" x2="' + W + '" y1="' + y(1).toFixed(1) + '" y2="' + y(1).toFixed(1) + '" stroke="#C43D2B" stroke-dasharray="4 4" stroke-width="1" vector-effect="non-scaling-stroke"/>' +
    '<path d="' + line + '" fill="none" stroke="#0D9488" stroke-width="1.8" vector-effect="non-scaling-stroke"/>' + dots + '</svg>');
}

function setMeta(el, text) { if (el && el.textContent !== text) { el.textContent = text; } }

function renderSuspects() {
  var p = L.api.predict;
  if (!p) { patch($('tgcLvSuspects'), '<p class="text-[12.5px] text-ink/60">No live prediction.</p>'); return; }
  var s = Array.isArray(p.suspects) ? p.suspects : [];
  var list = s.length ? '<ol class="space-y-2">' + s.slice(0, 5).map(function (x, i) {
    return '<li class="flex items-baseline justify-between gap-3"><span class="min-w-0 truncate"><span class="tgc-mono text-[11px] text-ink/45 mr-2">' + (i + 1) + '</span>' +
      '<span class="font-medium">' + esc(x.service) + '</span> <span class="tgc-mono text-[10.5px] text-ink/50">' + esc(x.signal || '') + '</span></span>' +
      '<span class="tgc-mono text-[12px]">z ' + esc(num(x.score, 2)) + '</span></li>';
  }).join('') + '</ol>' : '<p class="text-[12.5px] text-ink/60">No suspects in this window.</p>';
  var m = p.mitigation;
  var mit = m && m.suggestion ? '<div class="mt-4 pt-3 border-t border-ink/10"><div class="tgc-k">Suggested mitigation · a suggestion, not tested</div>' +
    '<p class="tgc-lv-claim mt-1">' + esc(m.suggestion) + (m.service ? ' <span class="tgc-mono text-[11px] text-ink/50">(' + esc(m.service) + (m.symptom ? ', ' + esc(m.symptom) : '') + ')</span>' : '') + '</p></div>' : '';
  patch($('tgcLvSuspects'), '<div class="tgc-k mb-2">Ranking rule: ' + esc(p.ranking_rule || 'z-score') + '</div>' + list + mit);
}

function renderServices() {
  var p = L.api.predict;
  if (!p || !p.service_risk) {
    patch($('tgcLvServices'), '<tr><td colspan="4" class="tgc-lv-empty">No live prediction.</td></tr>');
    return;
  }
  var suspects = (p.suspects || []).map(function (s) { return s.service; });
  var p95 = p.service_p95_ms || {};
  var rows = Object.keys(p.service_risk).map(function (k) { return { svc: k, z: p.service_risk[k] }; })
    .sort(function (a, b) { return b.z - a.z; });
  var top = Math.max(3, rows.length ? rows[0].z : 0);
  patch($('tgcLvServices'), rows.map(function (r) {
    var frac = util.clamp(r.z / top, 0, 1), hot = r.z >= 3;
    return '<tr><td class="font-medium">' + esc(r.svc) + '</td>' +
      '<td><div class="flex items-center gap-3"><span class="tgc-mono text-[12px] w-12">' + esc(num(r.z, 2)) + '</span>' +
      '<span class="tgc-track w-32 mt-0"><span class="tgc-fill" style="transform:scaleX(' + frac.toFixed(3) + ');background:' + (hot ? '#C43D2B' : '#0D9488') + '"></span></span></div></td>' +
      '<td class="tgc-mono text-[12px]">' + esc(ms(p95[r.svc])) + '</td>' +
      '<td>' + (suspects.indexOf(r.svc) >= 0 ? pill('#' + (suspects.indexOf(r.svc) + 1), hot ? 'tgc-p-vline' : 'tgc-p-line') : '') + '</td></tr>';
  }).join(''));
}

var SEV_PILL = { SEV1: 'tgc-p-bad', SEV2: 'tgc-p-vline', SEV3: 'tgc-p-aline' };
function renderIncidents() {
  var a = L.agent;
  setMeta($('tgcLvIncMeta'), a.state === 'ok' ? a.incidents.length + ' shown · ' + ago(a.at) : '');
  if (a.state !== 'ok') {
    patch($('tgcLiveIncidents'), '<tr><td colspan="6" class="tgc-lv-empty">' + (a.state === 'none' ? 'No agent configured.' : a.state === 'down' ? 'The agent did not answer.' : 'Waiting for the agent…') + '</td></tr>');
    return;
  }
  if (!a.incidents.length) {
    patch($('tgcLiveIncidents'), '<tr><td colspan="6" class="tgc-lv-empty">No incidents yet. The agent opens one when the API raises an alert (for example during <span class="tgc-mono">make demo</span>).</td></tr>');
    return;
  }
  patch($('tgcLiveIncidents'), a.incidents.map(function (i) {
    var b = i.brief || {};
    var rc = b.likely_root_cause && b.likely_root_cause.service;
    return '<tr data-lv-inc="' + esc(i.id) + '" tabindex="0" class="' + (i.id === L.sel ? 'is-sel' : '') + '" aria-selected="' + (i.id === L.sel) + '">' +
      '<td class="tgc-mono text-[12px]">' + esc(i.id) + '</td>' +
      '<td>' + pill(i.status || '–', i.status === 'resolved' ? 'tgc-p-line' : 'tgc-p-ok') + '</td>' +
      '<td>' + (b.severity ? pill(b.severity, SEV_PILL[b.severity] || 'tgc-p-line') : '–') + '</td>' +
      '<td>' + esc(rc || '–') + '</td>' +
      '<td title="' + esc(i.planner === 'llm' ? 'Written by the LLM planner (Claude)' : 'Written by the deterministic planner, no LLM') + '">' + planner(i.planner || b.planner, true) + '</td>' +
      '<td class="tgc-mono text-[12px]">' + esc(when(i.opened_at)) + '</td></tr>';
  }).join(''));
}

function claim(c) {
  if (!c || !c.text) { return ''; }
  var ev = Array.isArray(c.evidence) && c.evidence.length ? '<div class="tgc-lv-ev mt-0.5">evidence: ' + c.evidence.map(esc).join(', ') + '</div>' : '';
  return '<div class="mt-2"><p class="tgc-lv-claim">' + esc(c.text) + '</p>' + ev + '</div>';
}

function renderBrief() {
  var el = $('tgcLvBrief');
  if (L.agent.state !== 'ok' || !L.sel) {
    patch(el, '<div class="p-4 sm:p-5"><div class="tgc-k">Incident brief</div><p class="text-[12.5px] text-ink/60 mt-2">Select an incident to read the agent\'s brief.</p></div>');
    return;
  }
  var d = L.detail;
  if (!d || d.id !== L.sel) {
    patch(el, '<div class="p-4 sm:p-5"><div class="tgc-k">Incident brief · ' + esc(L.sel) + '</div><p class="text-[12.5px] text-ink/60 mt-2">' + (L.detailErr ? esc(L.detailErr) : 'Loading…') + '</p></div>');
    return;
  }
  var b = d.brief;
  if (!b) {
    patch(el, '<div class="p-4 sm:p-5"><div class="tgc-k">Incident brief · ' + esc(d.id) + '</div><p class="text-[12.5px] text-ink/60 mt-2">The agent has not written a brief for this incident yet (status ' + esc(d.status || '–') + ').</p></div>');
    return;
  }
  var rc = b.likely_root_cause || {};
  var actions = (b.recommended_actions || []).map(function (a) {
    return '<li class="tgc-lv-claim"><span class="font-medium">' + esc(a.action) + '</span> ' + esc(a.service || '') +
      (a.replicas ? ' → ' + esc(String(a.replicas)) + ' replicas' : '') + '<div class="tgc-lv-ev">' + esc(a.reason || '') + '</div></li>';
  }).join('');
  var audit = Array.isArray(d.audit) ? d.audit.length : 0;
  var postmortem = TG.agent.base() + '/incidents/' + encodeURIComponent(d.id) + '/postmortem';
  patch(el, '<div class="p-4 sm:p-5">' +
    '<div class="flex flex-wrap items-center gap-2"><div class="tgc-k mr-auto">Incident brief · ' + esc(d.id) + '</div>' + planner(b.planner) +
    (b.severity ? pill(b.severity, SEV_PILL[b.severity] || 'tgc-p-line') : '') + '</div>' +
    claim(b.summary) +
    '<div class="tgc-k mt-4">Likely root cause · ' + esc(rc.service || 'unknown') + '</div>' + (rc.claims || []).map(claim).join('') +
    (actions ? '<div class="tgc-k mt-4">Recommended actions · suggestions, need approval</div><ul class="mt-1 space-y-2">' + actions + '</ul>' : '') +
    '<div class="tgc-metrics grid grid-cols-3 gap-px mt-4">' +
      '<div class="tgc-metric"><span class="tgc-k">Evidence</span><span class="tgc-mono text-[13px]">' + (b.evidence || []).length + '</span></div>' +
      '<div class="tgc-metric"><span class="tgc-k">Claims removed</span><span class="tgc-mono text-[13px]">' + (b.removed_claims || []).length + '</span></div>' +
      '<div class="tgc-metric"><span class="tgc-k">Audit steps</span><span class="tgc-mono text-[13px]">' + audit + '</span></div>' +
    '</div>' +
    '<p class="mt-3 text-[12px]"><a class="tgc-link" href="' + esc(postmortem) + '" target="_blank" rel="noopener noreferrer">Postmortem (Markdown) ↗</a></p>' +
    '</div>');
}

function renderApprovals() {
  var a = L.agent;
  if (a.state !== 'ok') { patch($('tgcLvApprovals'), '<p class="tgc-lv-empty">' + (a.state === 'none' ? 'No agent configured.' : 'No data from the agent.') + '</p>'); return; }
  if (!a.approvals.length) { patch($('tgcLvApprovals'), '<p class="tgc-lv-empty">Nothing waits for a decision.</p>'); return; }
  patch($('tgcLvApprovals'), '<ul>' + a.approvals.map(function (x) {
    var busy = !!L.busy['approval:' + x.id];
    var args = x.args && typeof x.args === 'object' ? Object.keys(x.args).map(function (k) { return k + '=' + x.args[k]; }).join(' ') : '';
    return '<li class="flex flex-wrap items-center gap-3 px-4 sm:px-5 py-3 border-b border-ink/5">' +
      '<div class="min-w-0 flex-1"><div class="font-medium text-[13px]">' + esc(x.action) + ' <span class="tgc-mono text-[11.5px] text-ink/60">' + esc(args) + '</span></div>' +
      '<div class="tgc-lv-ev">' + esc(x.incident_id || '') + (x.reason ? ' · ' + esc(x.reason) : '') + '</div></div>' +
      '<button type="button" class="tgc-lv-btn is-ok" data-lv-approve="' + esc(String(x.id)) + '"' + (busy ? ' disabled' : '') + '>Approve</button>' +
      '<button type="button" class="tgc-lv-btn is-bad" data-lv-reject="' + esc(String(x.id)) + '"' + (busy ? ' disabled' : '') + '>Reject</button></li>';
  }).join('') + '</ul>');
}

function renderTasks() {
  var a = L.agent;
  if (a.state !== 'ok') { patch($('tgcLvTasks'), '<p class="tgc-lv-empty">' + (a.state === 'none' ? 'No agent configured.' : 'No data from the agent.') + '</p>'); return; }
  if (!a.tasks.length) { patch($('tgcLvTasks'), '<p class="tgc-lv-empty">No open tasks.</p>'); return; }
  patch($('tgcLvTasks'), '<ul>' + a.tasks.map(function (t) {
    var busy = !!L.busy['task:' + t.id];
    return '<li class="flex flex-wrap items-center gap-3 px-4 sm:px-5 py-3 border-b border-ink/5">' +
      '<div class="min-w-0 flex-1"><div class="font-medium text-[13px]">' + esc(t.title || 'task ' + t.id) + '</div>' +
      '<div class="tgc-lv-ev">' + esc([t.team, t.owner].filter(Boolean).join(' · ')) + (t.due_at ? ' · due ' + esc(when(t.due_at)) : '') + ' · ' + esc(t.incident_id || '') + '</div></div>' +
      '<button type="button" class="tgc-lv-btn" data-lv-done="' + esc(String(t.id)) + '"' + (busy ? ' disabled' : '') + '>Mark done</button></li>';
  }).join('') + '</ul>');
}

// ===================================================================== actions
function decide(id, verdict) {
  var key = 'approval:' + id;
  if (L.busy[key]) { return; }
  var item = L.agent.approvals.filter(function (x) { return String(x.id) === id; })[0];
  var what = item ? item.action + ' ' + JSON.stringify(item.args || {}) : 'approval ' + id;
  // A real, reversible cluster action runs when it is approved: confirm with the operator first.
  if (verdict === 'approve' && !window.confirm('Approve and run "' + what + '" on the cluster?')) { return; }
  L.busy[key] = true;
  renderApprovals();
  write(TG.agent.base(), '/approvals/' + encodeURIComponent(id) + '/' + verdict, { by: TG.state.userName || null }).then(function (r) {
    delete L.busy[key];
    if (r.ok) { TG.toast((verdict === 'approve' ? 'Approved: ' : 'Rejected: ') + what, verdict === 'approve' ? 'ok' : 'warn'); }
    else { TG.toast('Decision failed: ' + r.error, 'err'); }
    poll();
  });
}

function taskDone(id) {
  var key = 'task:' + id;
  if (L.busy[key]) { return; }
  L.busy[key] = true;
  renderTasks();
  write(TG.agent.base(), '/tasks/' + encodeURIComponent(id) + '/done', { by: TG.state.userName || null }).then(function (r) {
    delete L.busy[key];
    TG.toast(r.ok ? 'Task ' + id + ' marked done' : 'Could not mark the task done: ' + r.error, r.ok ? 'ok' : 'err');
    poll();
  });
}

function selectIncident(id) {
  if (!id) { return; }
  L.sel = id;
  L.detail = null;
  L.detailErr = '';
  renderIncidents();
  renderBrief();
  loadDetail(id).then(renderBrief);
}

util.on(view, 'click', function (e) {
  var t = e.target;
  if (!t || !t.closest) { return; }
  var el;
  if ((el = t.closest('[data-lv="refresh"]'))) { L.historyLoadedFor = ''; breakers = {}; poll(); return; }
  if ((el = t.closest('[data-lv-approve]'))) { decide(el.getAttribute('data-lv-approve'), 'approve'); return; }
  if ((el = t.closest('[data-lv-reject]'))) { decide(el.getAttribute('data-lv-reject'), 'reject'); return; }
  if ((el = t.closest('[data-lv-done]'))) { taskDone(el.getAttribute('data-lv-done')); return; }
  if ((el = t.closest('[data-lv-inc]'))) { selectIncident(el.getAttribute('data-lv-inc')); }
});

util.on(view, 'keydown', function (e) {
  if (e.key !== 'Enter' && e.key !== ' ') { return; }
  var row = e.target && e.target.closest && e.target.closest('[data-lv-inc]');
  if (row) { e.preventDefault(); selectIncident(row.getAttribute('data-lv-inc')); }
});

var form = $('tgcLvAgentForm'), input = $('tgcLvAgentInput');
util.on(input, 'input', function () { input._lvDirty = true; });
util.on(form, 'submit', function (e) {
  e.preventDefault();
  var problem = TG.agent.setBase(input.value);
  input._lvErr = !!problem;
  patch($('tgcLvAgentErr'), problem ? esc(problem) : '');
  if (problem) { input.setAttribute('aria-invalid', 'true'); return; }
  input.removeAttribute('aria-invalid');
  input._lvDirty = false;
  L.sel = null;
  L.detail = null;
  breakers = {};
  TG.toast(TG.agent.base() ? 'Agent URL saved: ' + TG.agent.base() : 'No agent configured', 'info');
  poll();
});

// ===================================================================== lifecycle
TG.bus.on('console:view', function (d) { if (d && d.view === 'live') { render(); start(); } else { stop(); } });
TG.bus.on('console:close', stop);
TG.bus.on('state:changed', function () { if (visible()) { L.historyLoadedFor = ''; poll(); } else { renderBadge(); } });
util.on(document, 'visibilitychange', function () { if (visible()) { start(); } });

TG.live = { poll: poll, state: function () { return L; } };
render();
})();
