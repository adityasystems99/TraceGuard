/* ===== 00-core.js ===== */
(function () {
'use strict';
// TraceGuard core runtime (window.TG). Shared state, utilities, event bus, modal shell, toast,
// render-loop gate and the backend bridge. Every other part builds on this; see CONTRACT.md.
var TG = window.TG = window.TG || {};

// ------------------------------------------------------------------ utilities
var util = TG.util = {
  esc: function (s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  },
  clamp: function (v, a, b) { return v < a ? a : (v > b ? b : v); },
  lerp: function (a, b, t) { return a + (b - a) * t; },
  smoothstep: function (e0, e1, x) {
    var t = util.clamp((x - e0) / (e1 - e0 || 1e-6), 0, 1);
    return t * t * (3 - 2 * t);
  },
  damp: function (current, target, lambda, dt) {
    return current + (target - current) * (1 - Math.exp(-lambda * dt));
  },
  dpr: function () { return Math.min(window.devicePixelRatio || 1, 1.75); },
  rand: function (min, max) { return min + Math.random() * (max - min); },
  hex: function (len) {
    var out = '';
    var bytes = new Uint8Array(Math.ceil(len / 2));
    if (window.crypto && window.crypto.getRandomValues) { window.crypto.getRandomValues(bytes); }
    else { for (var i = 0; i < bytes.length; i++) { bytes[i] = Math.floor(Math.random() * 256); } }
    for (var j = 0; j < bytes.length; j++) { out += ('0' + bytes[j].toString(16)).slice(-2); }
    return out.slice(0, len);
  },
  id: function (prefix, len) { return (prefix || '') + util.hex(len || 8); },
  fmtTime: function (sec) {
    sec = Math.max(0, sec || 0);
    var m = Math.floor(sec / 60), s = sec - m * 60;
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s.toFixed(1);
  },
  json: function (obj) { return JSON.stringify(obj, null, 2); },
  on: function (el, type, fn, opts) {
    if (!el) { return; }
    var passiveTypes = { scroll: 1, wheel: 1, touchstart: 1, touchmove: 1, pointermove: 1 };
    var o = opts || {};
    if (passiveTypes[type]) { o = { passive: true, capture: !!o.capture }; }
    el.addEventListener(type, fn, o);
  },
  copy: function (text) {
    text = String(text == null ? '' : text);
    var ok = false;
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none;';
    document.body.appendChild(ta);
    try {
      ta.focus({ preventScroll: true });
      ta.select();
      ta.setSelectionRange(0, text.length);
      ok = document.execCommand('copy');
    } catch (e) { ok = false; }
    document.body.removeChild(ta);
    if (!ok && navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(function () {}, function () {});
      ok = true;
    }
    return ok;
  },
  store: {
    get: function (key, fallback) {
      try {
        var raw = window.localStorage.getItem('traceguard.' + key);
        return raw == null ? fallback : JSON.parse(raw);
      } catch (e) { return fallback; }
    },
    set: function (key, value) {
      try { window.localStorage.setItem('traceguard.' + key, JSON.stringify(value)); return true; }
      catch (e) { return false; }
    }
  },
  reducedMotion: function () {
    return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  }
};

// ------------------------------------------------------------------ event bus
TG.bus = (function () {
  var handlers = {};
  return {
    on: function (evt, fn) { (handlers[evt] = handlers[evt] || []).push(fn); },
    off: function (evt, fn) {
      var list = handlers[evt]; if (!list) { return; }
      var i = list.indexOf(fn); if (i >= 0) { list.splice(i, 1); }
    },
    emit: function (evt, payload) {
      var list = (handlers[evt] || []).slice();
      for (var i = 0; i < list.length; i++) {
        try { list[i](payload); } catch (e) { if (window.console) { console.warn('[TG] handler for ' + evt + ' failed', e); } }
      }
    }
  };
})();

// ------------------------------------------------------------------ domains (shared copy)
TG.domains = [
  {
    key: 'obs', num: '01', name: 'Microservice reliability & observability', short: 'Observability',
    color: '#2563EB', tw: 'cobalt', eyebrow: '01 · Observability',
    description: 'OpenTelemetry spans from every service are folded into 10-second windows per service: request rate, error ratio and p50/p95/p99 latency, joined along the live call graph.',
    stack: ['OpenTelemetry', 'OTLP / Kafka', 'Prometheus', 'Grafana', 'Jaeger'],
    sampleTrace: {
      resource: { 'service.name': 'checkoutservice', 'k8s.namespace': 'default', 'telemetry.sdk': 'opentelemetry' },
      span: { trace_id: '4bf92f3577b34da6a3ce929d0e0e4736', span_id: '00f067aa0ba902b7', name: 'POST /cart/checkout',
        kind: 'SERVER', duration_ms: 182.4, status: 'OK' },
      window: { start: '2026-12-21T10:42:30Z', size_s: 10, rps: 41.6, error_ratio: 0.004, p99_ms: 212 }
    }
  },
  {
    key: 'pred', num: '02', name: 'Predictive failure detection', short: 'Predictive detection',
    color: '#D97706', tw: 'amber2', eyebrow: '02 · Predictive detection',
    description: 'A call-graph-masked Transformer reads the last three minutes of windows and estimates the probability of an SLO breach in the next 60 seconds, with the services most likely at fault.',
    stack: ['PyTorch', 'Call-graph attention', 'Masked pre-training', 'FastAPI', 'Kafka consumer'],
    sampleTrace: {
      model: 'transformer_s2', horizon_s: 60, lookback_windows: 18,
      prediction: { failure_probability: 0.71, alert: true, estimated_seconds_to_failure: 45 },
      suspects: [{ service: 'cartservice', signal: 'srv_p95', z: 6.2 }, { service: 'redis-cart', signal: 'in_err', z: 4.8 }]
    }
  },
  {
    key: 'dist', num: '03', name: 'Distributed systems', short: 'Distributed systems',
    color: '#0D9488', tw: 'teal2', eyebrow: '03 · Distributed systems',
    description: 'Eleven services on Kubernetes, spans streamed through a single-partition Kafka topic, one active predictor with hot standbys, and idempotent consumers that survive restarts.',
    stack: ['Kubernetes', 'Helm', 'Kafka (KRaft)', 'Circuit breakers', 'Chaos Mesh'],
    sampleTrace: {
      topology: { services: 11, edges: 15, active_predictor: 'traceguard-predictor-0' },
      kafka: { topic: 'otlp_spans', partitions: 1, consumer_group: 'traceguard-predictor', lag: 4 },
      fault: { kind: 'NetworkChaos', target: 'cartservice', delay_ms: 400, duration_s: 120 }
    }
  },
  {
    key: 'inc', num: '04', name: 'Incident response', short: 'Incident response',
    color: '#C43D2B', tw: 'verm', eyebrow: '04 · Incident response',
    description: 'An incident agent gathers evidence with read-only tools, cites every claim, proposes reversible actions that a human approves, and writes the postmortem with its audit trail.',
    stack: ['Incident agent', 'PostgreSQL audit log', 'Human approval', 'Runbooks', 'Postmortems'],
    sampleTrace: {
      incident_id: 'inc-1797832530', status: 'briefed', planner: 'deterministic',
      evidence: ['trace:4bf92f35…', 'metric:srv_p95{cartservice}', 'deploy:cartservice@rev-41'],
      proposed_action: { action: 'rollout_undo', target: 'cartservice', approval: 'required' }
    }
  }
];

// ------------------------------------------------------------------ shared state
// The bridge works with an API *base* URL, like the dashboard's config.json "apiBaseUrl":
// health = {base}/healthz (a real TraceGuard API route); work start = {base}/v1/work/start (a
// proposed contract that the API in this repository does not implement). Without a configured
// base on a hosted page, nothing is sent: the page then only runs labelled simulations.
var PROPOSED_WORK_PATH = '/v1/work/start';
var LOCAL_PAGE = location.protocol === 'file:' || /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
var DEFAULT_BASE = LOCAL_PAGE ? 'http://localhost:8000' : '';
TG.state = {
  nodeId: util.store.get('nodeId', null),
  userName: util.store.get('userName', null),
  apiUrl: util.store.get('apiBase', null),
  token: '',                       // never persisted
  clusterId: util.store.get('clusterId', 'tg-prod-eu-1'),
  health: 'unknown',
  lastJob: null,
  jobs: []
};

TG.setState = function (patch) {
  var keys = Object.keys(patch || {});
  for (var i = 0; i < keys.length; i++) { TG.state[keys[i]] = patch[keys[i]]; }
  ['nodeId', 'userName', 'apiUrl', 'clusterId'].forEach(function (k) {
    if (Object.prototype.hasOwnProperty.call(patch || {}, k)) { util.store.set(k === 'apiUrl' ? 'apiBase' : k, TG.state[k]); }
  });
  TG.bus.emit('state:changed', TG.state);
};

TG.jobs = {
  add: function (job) {
    TG.state.jobs.unshift(job);
    if (TG.state.jobs.length > 50) { TG.state.jobs.length = 50; }
    if (job.mode !== 'BOOT') { TG.state.lastJob = job; }
    TG.bus.emit('jobs:changed', TG.state.jobs);
  },
  count: function () { return TG.state.jobs.length; }
};

// ------------------------------------------------------------------ backend bridge
function trimBase(url) { return String(url || '').trim().replace(/\/+$/, ''); }
TG.api = {
  /** Deployment default: config.json apiBaseUrl (set by loadConfig), else localhost on a local page. */
  configBase: null,
  defaultBase: function () { return TG.api.configBase !== null ? TG.api.configBase : DEFAULT_BASE; },
  base: function () {
    var override = typeof window.TRACEGUARD_API_URL === 'string' && window.TRACEGUARD_API_URL;
    return trimBase(override || TG.state.apiUrl || TG.api.defaultBase());
  },
  configured: function () { return TG.api.base() !== ''; },
  /** Proposed work-start endpoint (not implemented by this repository's API). */
  url: function () { var b = TG.api.base(); return b ? b + PROPOSED_WORK_PATH : ''; },
  displayUrl: function () { return TG.api.url() || 'https://<your-api>' + PROPOSED_WORK_PATH; },
  /** Check a base URL (API or agent). Returns '' when it is usable, else a message for the user. */
  checkBase: function (url) {
    url = trimBase(url);
    var u;
    try { u = new URL(url); } catch (e) { return 'Enter a full http:// or https:// URL without spaces.'; }
    if (!/^https?:$/.test(u.protocol) || /\s/.test(url)) { return 'Enter a full http:// or https:// URL without spaces.'; }
    if (u.username || u.password) { return 'Do not put credentials in the URL.'; }
    var localTarget = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(u.hostname);
    if (location.protocol === 'https:' && u.protocol === 'http:' && !localTarget) {
      return 'This page is served over https, so the browser blocks an http:// URL (mixed content). Use https://.';
    }
    return '';
  },
  /** Validate and save a base URL. Returns '' when saved, else a message. An empty value clears it. */
  setBase: function (url) {
    url = trimBase(url);
    if (url === '') { TG.setState({ apiUrl: null }); return ''; }
    var problem = TG.api.checkBase(url);
    if (problem) { return problem; }
    TG.setState({ apiUrl: url });
    if (TG.state.health === 'none') { TG.state.health = 'unknown'; TG.bus.emit('health:changed', TG.state.health); }
    return '';
  },
  healthUrl: function () { var b = TG.api.base(); return b ? b + '/healthz' : ''; },
  /** Same-origin /config.json (written by the deployment, as for the dashboard). Never throws.
   *  <meta name="traceguard-config" content="..."> overrides the URL; an empty content skips the
   *  fetch (the standalone frontend/ build has no config.json, so it would only log a 404). */
  loadConfig: function () {
    if (!/^https?:$/.test(location.protocol) || typeof fetch !== 'function') { return Promise.resolve(); }
    var meta = document.querySelector('meta[name="traceguard-config"]');
    var configUrl = meta ? (meta.getAttribute('content') || '').trim() : '/config.json';
    if (!configUrl) { return Promise.resolve(); }
    return fetch(configUrl, { cache: 'no-store', credentials: 'same-origin' }).then(function (r) {
      var type = r.headers.get('content-type') || '';
      if (!r.ok || type.indexOf('json') < 0) { return; }
      return r.json().then(function (cfg) {
        function pick(key) {
          var base = cfg && typeof cfg[key] === 'string' ? trimBase(cfg[key]) : '';
          if (base && base.charAt(0) === '/') { base = location.origin + base; }
          return base === '' || /^https?:\/\/[^\s]+$/i.test(base) ? base : null;
        }
        var api = pick('apiBaseUrl'), agent = pick('agentBaseUrl');
        if (api !== null) { TG.api.configBase = api; }
        if (agent !== null) { TG.agent.configBase = agent; }
        TG.bus.emit('state:changed', TG.state);
      });
    }).catch(function () { /* no config: keep the defaults */ });
  },
  buildBody: function (domains, clusterId) {
    return {
      cluster_id: clusterId || TG.state.clusterId || 'tg-prod-eu-1',
      node_id: TG.state.nodeId || null,
      requested_by: TG.state.userName || 'anonymous',
      domains: (domains && domains.length ? domains : ['obs', 'pred', 'dist', 'inc']),
      idempotency_key: util.id('idem_', 16),
      submitted_at: new Date().toISOString()
    };
  },
  curl: function (body) {
    body = body || TG.api.buildBody();
    var lines = ['curl -X POST \'' + TG.api.displayUrl() + '\' \\', '  -H \'Content-Type: application/json\' \\'];
    if (TG.state.token) { lines.push('  -H \'Authorization: Bearer ****\' \\'); }
    lines.push('  -H \'Idempotency-Key: ' + body.idempotency_key + '\' \\');
    lines.push('  -d \'' + JSON.stringify(body) + '\'');
    return lines.join('\n');
  },
  fetchSpec: function (body) {
    body = body || TG.api.buildBody();
    return [
      'const controller = new AbortController();',
      'const timer = setTimeout(() => controller.abort(), 8000);',
      '// Proposed contract: the TraceGuard API in this repository does not implement it yet.',
      'const res = await fetch(' + JSON.stringify(TG.api.displayUrl()) + ', {',
      '  method: "POST",',
      '  headers: {',
      '    "Content-Type": "application/json",',
      '    "Idempotency-Key": ' + JSON.stringify(body.idempotency_key) + ',',
      (TG.state.token ? '    "Authorization": "Bearer <token>",' : '    // "Authorization": "Bearer <token>",'),
      '  },',
      '  body: JSON.stringify(' + JSON.stringify(body, null, 2).split('\n').join('\n  ') + '),',
      '  signal: controller.signal,',
      '});',
      'clearTimeout(timer);',
      'const job = await res.json();'
    ].join('\n');
  },
  _timed: function (url, options, timeoutMs) {
    var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var t0 = performance.now();
    var timer = controller ? setTimeout(function () { controller.abort(); }, timeoutMs) : null;
    if (controller) { options.signal = controller.signal; }
    return fetch(url, options).then(function (res) {
      if (timer) { clearTimeout(timer); }
      var ms = Math.round(performance.now() - t0);
      return res.text().then(function (text) {
        var json = null;
        try { json = text ? JSON.parse(text) : null; } catch (e) { json = { raw: text.slice(0, 2000) }; }
        return { ok: res.ok, status: res.status, ms: ms, json: json, error: res.ok ? null : ('HTTP ' + res.status) };
      });
    }, function (err) {
      if (timer) { clearTimeout(timer); }
      var aborted = err && err.name === 'AbortError';
      return { ok: false, status: null, ms: Math.round(performance.now() - t0), json: null,
        error: aborted ? 'Timed out after ' + timeoutMs + ' ms' : 'Network error (backend unreachable or CORS blocked)' };
    });
  },
  _noBackend: function () {
    return Promise.resolve({ ok: false, status: null, ms: 0, json: null,
      error: 'No backend configured for this deployment (simulated only); nothing was sent' });
  },
  ping: function () {
    if (!TG.api.configured()) {
      TG.state.health = 'none';
      TG.bus.emit('health:changed', TG.state.health);
      return TG.api._noBackend();
    }
    return TG.api._timed(TG.api.healthUrl(), { method: 'GET', headers: { Accept: 'application/json' } }, 3000)
      .then(function (r) {
        TG.state.health = r.ok ? 'up' : 'down';
        TG.bus.emit('health:changed', TG.state.health);
        return r;
      });
  },
  start: function (body, opts) {
    if (!TG.api.configured()) { return TG.api._noBackend(); }
    var headers = { 'Content-Type': 'application/json', Accept: 'application/json', 'Idempotency-Key': body.idempotency_key };
    if (TG.state.token) { headers.Authorization = 'Bearer ' + TG.state.token; }
    return TG.api._timed(TG.api.url(), { method: 'POST', headers: headers, body: JSON.stringify(body) },
      (opts && opts.timeoutMs) || 8000);
  },
  simulate: function (body) {
    return new Promise(function (resolve) {
      var ms = Math.round(util.rand(620, 1100));
      setTimeout(function () {
        resolve({
          ok: true, status: 202, ms: ms,
          json: {
            job_id: util.id('job_', 8), status: 'completed', mode: 'SIMULATED',
            cluster_id: body.cluster_id, domains: body.domains, idempotency_key: body.idempotency_key,
            steps: body.domains.map(function (d) {
              var dom = TG.domains.filter(function (x) { return x.key === d; })[0];
              return { domain: d, name: dom ? dom.short : d, status: 'ok', duration_ms: Math.round(util.rand(40, 260)) };
            }),
            note: 'Dry run: no backend was contacted. Numbers are simulated.'
          }
        });
      }, ms);
    });
  }
};

// The incident agent (traceguard/agent/service.py) has its own base URL, like the dashboard's
// config.json "agentBaseUrl". Resolution: window.TRACEGUARD_AGENT_URL, the value saved on this
// page, config.json, then http://localhost:8001 on a local page ('' = no agent on a hosted page).
var DEFAULT_AGENT_BASE = LOCAL_PAGE ? 'http://localhost:8001' : '';
TG.agent = {
  configBase: null,
  defaultBase: function () { return TG.agent.configBase !== null ? TG.agent.configBase : DEFAULT_AGENT_BASE; },
  base: function () {
    var override = typeof window.TRACEGUARD_AGENT_URL === 'string' && window.TRACEGUARD_AGENT_URL;
    return trimBase(override || util.store.get('agentBase', null) || TG.agent.defaultBase());
  },
  configured: function () { return TG.agent.base() !== ''; },
  /** Validate and save. Returns '' when saved, else a message. An empty value goes back to the default. */
  setBase: function (url) {
    url = trimBase(url);
    if (url !== '') {
      var problem = TG.api.checkBase(url);
      if (problem) { return problem; }
    }
    util.store.set('agentBase', url || null);
    TG.bus.emit('state:changed', TG.state);
    return '';
  }
};

// ------------------------------------------------------------------ toast
TG.toast = function (message, kind) {
  var root = document.getElementById('tgToast');
  if (!root) {
    root = document.createElement('div');
    root.id = 'tgToast';
    root.setAttribute('role', 'status');
    root.setAttribute('aria-live', 'polite');
    document.body.appendChild(root);
  }
  var colors = { info: '#2563EB', ok: '#0D9488', warn: '#D97706', err: '#C43D2B' };
  var item = document.createElement('div');
  item.className = 'tg-toast-item';
  item.innerHTML = '<span class="tg-toast-dot" style="background:' + (colors[kind] || colors.info) + '"></span><span>' + util.esc(message) + '</span>';
  root.appendChild(item);
  while (root.children.length > 4) { root.removeChild(root.firstChild); }
  requestAnimationFrame(function () { item.classList.add('is-in'); });
  setTimeout(function () {
    item.classList.remove('is-in');
    setTimeout(function () { if (item.parentNode) { item.parentNode.removeChild(item); } }, 320);
  }, 3200);
};

// ------------------------------------------------------------------ render-loop gate
TG.loop = (function () {
  var reasons = {};
  function count() { return Object.keys(reasons).length; }
  return {
    suspend: function (reason) {
      var was = count() === 0;
      reasons[reason || 'other'] = true;
      if (was) { TG.bus.emit('loop:suspend', { reason: reason }); }
    },
    resume: function (reason) {
      delete reasons[reason || 'other'];
      if (count() === 0) { TG.bus.emit('loop:resume', { reason: reason }); }
    },
    active: function () { return count() === 0; }
  };
})();

// ------------------------------------------------------------------ modal shell
TG.modal = (function () {
  var stack = [];
  var lastFocus = {};
  function el(id) { return document.getElementById(id); }
  function focusables(root) {
    return root.querySelectorAll('a[href],button:not([disabled]),input:not([disabled]),select,textarea,[tabindex]:not([tabindex="-1"])');
  }
  function syncHtml() { document.documentElement.classList.toggle('tg-modal-open', stack.length > 0); }
  var api = {
    open: function (id) {
      var m = el(id);
      if (!m) { return false; }
      if (stack.indexOf(id) >= 0) { return true; }
      lastFocus[id] = document.activeElement;
      stack.push(id);
      m.classList.add('is-open');
      m.setAttribute('aria-hidden', 'false');
      syncHtml();
      requestAnimationFrame(function () {
        m.classList.add('is-visible');
        var f = focusables(m.querySelector('.tg-modal-panel') || m);
        if (f.length) { try { f[0].focus({ preventScroll: true }); } catch (e) {} }
      });
      TG.bus.emit('modal:open', { id: id });
      return true;
    },
    close: function (id) {
      var m = el(id);
      var i = stack.indexOf(id);
      if (!m || i < 0) { return false; }
      stack.splice(i, 1);
      m.classList.remove('is-visible');
      m.setAttribute('aria-hidden', 'true');
      setTimeout(function () { if (stack.indexOf(id) < 0) { m.classList.remove('is-open'); } }, 300);
      syncHtml();
      var back = lastFocus[id];
      if (back && back.focus && document.contains(back)) { try { back.focus({ preventScroll: true }); } catch (e) {} }
      TG.bus.emit('modal:close', { id: id });
      return true;
    },
    closeAll: function () { stack.slice().reverse().forEach(api.close); },
    isOpen: function (id) { return id ? stack.indexOf(id) >= 0 : stack.length > 0; },
    top: function () { return stack[stack.length - 1] || null; }
  };
  return api;
})();

// ------------------------------------------------------------------ console bridge
TG.consoleApp = TG.consoleApp || null;
TG.openConsole = function (view) {
  TG.modal.closeAll();
  if (TG.consoleApp && typeof TG.consoleApp.open === 'function') { TG.consoleApp.open(view || 'overview'); }
  else { TG.toast('The System Console is not available.', 'err'); }
};
TG.opening = TG.opening || null;

// ------------------------------------------------------------------ delegated clicks + keys
util.on(document, 'click', function (e) {
  var t = e.target;
  if (!t || !t.closest) { return; }
  var closer = t.closest('[data-modal-close]');
  if (closer) {
    var modal = closer.closest('.tg-modal');
    if (modal) { e.preventDefault(); TG.modal.close(modal.id); return; }
  }
  var opener = t.closest('[data-open-modal]');
  if (opener) { e.preventDefault(); TG.modal.open(opener.getAttribute('data-open-modal')); return; }
  var consoleBtn = t.closest('[data-open-console]');
  if (consoleBtn) { e.preventDefault(); TG.openConsole(consoleBtn.getAttribute('data-open-console') || 'overview'); }
});

util.on(document, 'keydown', function (e) {
  if (e.key === 'Escape' && TG.modal.isOpen()) {
    e.preventDefault();
    TG.modal.close(TG.modal.top());
  } else if (e.key === 'Tab' && TG.modal.isOpen()) {
    var m = document.getElementById(TG.modal.top());
    var panel = m && (m.querySelector('.tg-modal-panel') || m);
    if (!panel) { return; }
    var f = panel.querySelectorAll('a[href],button:not([disabled]),input:not([disabled]),select,textarea,[tabindex]:not([tabindex="-1"])');
    if (!f.length) { return; }
    var first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }
});

util.on(document, 'visibilitychange', function () {
  if (document.hidden) { TG.loop.suspend('hidden'); } else { TG.loop.resume('hidden'); }
});

// ------------------------------------------------------------------ boot job (history never empty)
TG.jobs.add({
  id: 'job_boot0001', mode: 'BOOT', status: 'completed', http: null, domains: ['obs', 'pred', 'dist', 'inc'],
  cluster: TG.state.clusterId, startedAt: Date.now(), durationMs: 0, endpoint: '(local)',
  response: { message: 'Control plane booted. No backend contacted.' }
});

// ------------------------------------------------------------------ deployment config
TG.api.loadConfig();
})();
