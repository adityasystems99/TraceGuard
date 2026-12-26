/* ===== 35-modals.js ===== */
(function () {
'use strict';
// TraceGuard modals (35-modals.js): Sign in, Login, Explore, Start launchpad, Start the Work (backend
// bridge) and the 16:9 video export studio. The modal shell (open/close/Esc/focus trap) is TG.modal in
// core; this part fills the panels and wires their controls. Markup and styles: 30-modals.html.

var U = TG.util;
var MODALS = ['signinModal', 'loginModal', 'exploreModal', 'startModal', 'workModal', 'exportModal'];
var onOpen = {};
var onClose = {};

function $(id) { return document.getElementById(id); }
function show(el, visible) { el.hidden = !visible; }

// TG.modal focuses the first focusable control in its own rAF; ours is queued later, so it wins.
function focusSoon(el) {
  requestAnimationFrame(function () {
    if (el && !el.disabled) { try { el.focus({ preventScroll: true }); } catch (e) { /* element gone */ } }
  });
}

function copyText(text, what) {
  var ok = U.copy(text);
  TG.toast(ok ? what + ' copied to the clipboard.' : 'Copy failed. Select the text and copy it manually.', ok ? 'ok' : 'err');
}

// User labels: no control characters, single spaces, at most 40 characters.
function cleanLabel(value) {
  return String(value || '').replace(/[\x00-\x1f\x7f]/g, '').replace(/\s+/g, ' ').trim().slice(0, 40);
}

function setMsg(el, text, kind) {
  el.textContent = text || '';
  if (kind) { el.setAttribute('data-kind', kind); } else { el.removeAttribute('data-kind'); }
}

// Pretty-printed, syntax-highlighted JSON. Every piece of text is escaped before it is wrapped.
function highlightJson(value) {
  var src = typeof value === 'string' ? value : U.json(value);
  var re = /("(?:\\u[0-9a-fA-F]{4}|\\[^u]|[^\\"])*")(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;
  var out = '';
  var last = 0;
  var m;
  while ((m = re.exec(src))) {
    out += U.esc(src.slice(last, m.index));
    var cls = m[1] ? (m[2] ? 'tgm-jk' : 'tgm-js') : (m[3] ? 'tgm-jb' : 'tgm-jn');
    out += '<span class="' + cls + '">' + U.esc(m[1] || m[0]) + '</span>' + (m[2] ? U.esc(m[2]) : '');
    last = re.lastIndex;
  }
  return out + U.esc(src.slice(last));
}

// A modal opened from inside another one (e.g. the launchpad) stacks above it: z 50..55, below the toast.
TG.bus.on('modal:open', function (p) {
  if (!p || MODALS.indexOf(p.id) < 0) { return; }
  var below = MODALS.filter(function (id) { return id !== p.id && TG.modal.isOpen(id); }).length;
  $(p.id).style.zIndex = String(50 + below);
  if (onOpen[p.id]) { onOpen[p.id](); }
});
TG.bus.on('modal:close', function (p) { if (p && onClose[p.id]) { onClose[p.id](); } });

// ============================================================== Sign in (local collector identity)
(function signin() {
  var form = $('tgmSigninForm');
  var input = $('tgmSigninName');
  var err = $('tgmSigninErr');
  var current = $('tgmSigninCurrent');
  var done = $('tgmSigninDone');
  var idEl = $('tgmSigninId');

  function setView(isDone) { show(form, !isDone); show(done, isDone); }
  function clearError() { err.textContent = ''; input.removeAttribute('aria-invalid'); }

  U.on(form, 'submit', function (e) {
    e.preventDefault();
    var label = cleanLabel(input.value);
    if (!label) {
      err.textContent = 'Enter a name or team label (up to 40 characters).';
      input.setAttribute('aria-invalid', 'true');
      input.focus();
      return;
    }
    clearError();
    var nodeId = U.id('tg-node-', 8);
    TG.setState({ nodeId: nodeId, userName: label });
    idEl.textContent = nodeId;
    $('tgmSigninWho').textContent = label;
    setView(true);
    $('tgmSigninCopy').focus();
    TG.toast('Collector ' + nodeId + ' saved in this browser.', 'ok');
  });
  U.on(input, 'input', clearError);
  U.on($('tgmSigninCopy'), 'click', function () { copyText(idEl.textContent, 'Collector ID'); });
  U.on($('tgmSigninAgain'), 'click', function () { setView(false); input.focus(); input.select(); });

  onOpen.signinModal = function () {
    setView(false);
    clearError();
    input.value = TG.state.userName || '';
    current.textContent = TG.state.nodeId ? 'This browser already holds ' + TG.state.nodeId + '. A new ID replaces it.' : '';
    show(current, !!TG.state.nodeId);
    focusSoon(input);
  };
})();

// ============================================================== Login (simulated two-step session)
(function login() {
  var steps = [$('tgmLoginStep1'), $('tgmLoginStep2'), $('tgmLoginStep3')];
  var marks = document.querySelectorAll('#loginModal .tgm-step');
  var user = $('tgmLoginUser');
  var userErr = $('tgmLoginUserErr');
  var code = $('tgmLoginCode');
  var codeErr = $('tgmLoginCodeErr');
  var expected = '';
  var label = '';

  function go(n) {
    steps.forEach(function (s, i) { show(s, i === n); });
    for (var i = 0; i < marks.length; i++) {
      marks[i].classList.toggle('is-done', i < n);
      marks[i].classList.toggle('is-on', i === n);
      if (i === n) { marks[i].setAttribute('aria-current', 'step'); } else { marks[i].removeAttribute('aria-current'); }
    }
  }
  function fail(input, msgEl, text) { msgEl.textContent = text; input.setAttribute('aria-invalid', 'true'); input.focus(); }
  function clear(input, msgEl) { msgEl.textContent = ''; input.removeAttribute('aria-invalid'); }

  U.on(steps[0], 'submit', function (e) {
    e.preventDefault();
    label = cleanLabel(user.value);
    if (!label) { fail(user, userErr, 'Enter an operator label (up to 40 characters).'); return; }
    clear(user, userErr);
    expected = String(100000 + parseInt(U.hex(5), 16) % 900000);   // 6-digit demo code
    $('tgmLoginCodeShow').textContent = expected.slice(0, 3) + ' ' + expected.slice(3);
    $('tgmLoginFor').textContent = label;
    code.value = '';
    clear(code, codeErr);
    go(1);
    code.focus();
  });
  U.on(user, 'input', function () { clear(user, userErr); });
  U.on(code, 'input', function () {
    var digits = code.value.replace(/\D/g, '').slice(0, 6);
    if (digits !== code.value) { code.value = digits; }
    clear(code, codeErr);
  });
  U.on(steps[1], 'submit', function (e) {
    e.preventDefault();
    if (code.value !== expected) {
      fail(code, codeErr, code.value.length < 6 ? 'Enter all 6 digits.' : 'That code does not match the simulated authenticator.');
      return;
    }
    TG.setState({ userName: label });
    $('tgmLoginWho').textContent = label;
    $('tgmLoginSess').textContent = U.id('sess_', 12);
    $('tgmLoginAt').textContent = new Date().toLocaleString();
    go(2);
    $('tgmLoginOpen').focus();
    TG.toast('Signed in as ' + label + ' (simulated session).', 'ok');
  });
  U.on($('tgmLoginBack'), 'click', function () { go(0); user.focus(); });
  U.on($('tgmLoginRestart'), 'click', function () { go(0); user.focus(); user.select(); });

  onOpen.loginModal = function () {
    go(0);
    clear(user, userErr);
    user.value = TG.state.userName || '';
    focusSoon(user);
  };
})();

// ============================================================== Explore (4-stage pipeline tabs)
(function explore() {
  var STAGE = ['OBS', 'AI', 'MESH', 'IR'];
  var tablist = $('tgmExploreTabs');
  var panel = $('tgmExplorePanel');
  var active = 0;

  tablist.innerHTML = TG.domains.map(function (d, i) {
    return '<button type="button" role="tab" id="tgmExTab' + i + '" class="tgm-ptab" aria-controls="tgmExplorePanel"' +
      ' aria-selected="false" tabindex="-1" style="--tgm-c:' + U.esc(d.color) + '">' +
      '<span class="tgm-ptab-num">' + U.esc(d.num) + ' ' + STAGE[i] + '</span>' +
      '<span class="tgm-ptab-name">' + U.esc(d.short) + '</span>' +
      (i < TG.domains.length - 1 ? '<span class="tgm-ptab-arrow" aria-hidden="true">&rarr;</span>' : '') + '</button>';
  }).join('');
  var tabs = tablist.querySelectorAll('[role="tab"]');

  function select(i, focus) {
    active = (i + tabs.length) % tabs.length;
    var d = TG.domains[active];
    for (var j = 0; j < tabs.length; j++) {
      tabs[j].setAttribute('aria-selected', j === active ? 'true' : 'false');
      tabs[j].tabIndex = j === active ? 0 : -1;
    }
    panel.setAttribute('aria-labelledby', tabs[active].id);
    panel.style.setProperty('--tgm-c', d.color);
    $('tgmExEyebrow').textContent = 'Stage ' + d.num + ' / 04 · ' + STAGE[active] + ' · ' + d.short;
    $('tgmExName').textContent = d.name;
    $('tgmExDesc').textContent = d.description;
    $('tgmExStack').innerHTML = d.stack.map(function (t) { return '<li class="tgm-tag">' + U.esc(t) + '</li>'; }).join('');
    $('tgmExFile').textContent = d.key + '.trace.json';
    $('tgmExCode').innerHTML = highlightJson(d.sampleTrace);
    $('tgmExCode').scrollTop = 0;
    var toConsole = $('tgmExConsole');
    toConsole.setAttribute('data-open-console', d.key);
    toConsole.firstChild.nodeValue = 'Open ' + d.short + ' in console ';
    if (focus) { tabs[active].focus(); }
  }

  U.on(tablist, 'click', function (e) {
    var tab = e.target.closest('[role="tab"]');
    if (tab) { select(Array.prototype.indexOf.call(tabs, tab), false); }
  });
  U.on(tablist, 'keydown', function (e) {
    var moves = { ArrowRight: active + 1, ArrowDown: active + 1, ArrowLeft: active - 1, ArrowUp: active - 1, Home: 0, End: tabs.length - 1 };
    if (!(e.key in moves)) { return; }
    e.preventDefault();
    select(moves[e.key], true);
  });
  U.on($('tgmExCopy'), 'click', function () { copyText(U.json(TG.domains[active].sampleTrace), 'Trace JSON'); });

  select(0, false);
  onOpen.exploreModal = function () { focusSoon(tabs[active]); };
})();

// ============================================================== Start launchpad
(function launchpad() {
  $('tgmStartDomains').innerHTML = TG.domains.map(function (d) {
    return '<div class="tgm-dcard" style="--tgm-c:' + U.esc(d.color) + '">' +
      '<p class="tgm-dcard-num">' + U.esc(d.num) + '</p>' +
      '<p class="tgm-dcard-name">' + U.esc(d.short) + '</p>' +
      '<p class="tgm-dcard-stack">' + U.esc(d.stack.slice(0, 3).join(' · ')) + '</p></div>';
  }).join('');
  // Modals later in the DOM would paint over earlier ones, so the launchpad closes before opening the next.
  U.on($('tgmStartEntries'), 'click', function (e) {
    var btn = e.target.closest('[data-tgm-goto]');
    if (!btn) { return; }
    TG.modal.close('startModal');
    TG.modal.open(btn.getAttribute('data-tgm-goto'));
  });
})();

// ============================================================== Start the Work (backend bridge)
(function work() {
  var TIMEOUT_MS = 8000;
  var CLUSTER_RE = /^[a-z0-9][a-z0-9._-]{0,62}$/i;
  var urlIn = $('tgmWorkUrl');
  var urlMsg = $('tgmWorkUrlMsg');
  var tokenIn = $('tgmWorkToken');
  var tokenShow = $('tgmWorkTokenShow');
  var clusterIn = $('tgmWorkCluster');
  var clusterMsg = $('tgmWorkClusterMsg');
  var domainsBox = $('tgmWorkDomains');
  var domainsMsg = $('tgmWorkDomainsMsg');
  var curlEl = $('tgmWorkCurl');
  var logEl = $('tgmWorkLog');
  var httpBadge = $('tgmWorkHttp');
  var modeBadge = $('tgmWorkMode');
  var healthBadge = $('tgmWorkHealth');
  var banner = $('tgmWorkFallback');
  var respEl = $('tgmWorkResp');
  var respCopy = $('tgmWorkRespCopy');
  var startBtn = $('tgmWorkStart');
  var simBtn = $('tgmWorkSim');
  var pingBtn = $('tgmWorkPing');
  var running = false;
  var lastResponse = null;
  var urlTimer = 0;
  var clusterTimer = 0;
  // One key per logical request: retries after a failure reuse it, so a backend that honours
  // Idempotency-Key never creates a duplicate job. A new key is drawn after each completed job.
  var draftKey = U.id('idem_', 16);

  domainsBox.innerHTML = TG.domains.map(function (d) {
    return '<label class="tgm-check" style="--tgm-c:' + U.esc(d.color) + '"><input type="checkbox" value="' + U.esc(d.key) + '" checked>' +
      '<span class="tgm-check-box" aria-hidden="true"></span><span class="tgm-check-num">' + U.esc(d.num) + '</span>' +
      '<span class="tgm-check-name">' + U.esc(d.short) + '</span></label>';
  }).join('');
  var boxes = domainsBox.querySelectorAll('input');

  function overridden() { return typeof window.TRACEGUARD_API_URL === 'string' && !!window.TRACEGUARD_API_URL; }
  function selectedDomains() {
    return Array.prototype.filter.call(boxes, function (b) { return b.checked; }).map(function (b) { return b.value; });
  }
  function clusterValue() { return clusterIn.value.trim(); }
  function body() {
    var cluster = clusterValue();
    var b = TG.api.buildBody(selectedDomains(), CLUSTER_RE.test(cluster) ? cluster : TG.state.clusterId);
    b.idempotency_key = draftKey;
    return b;
  }
  function refreshCurl() { curlEl.textContent = TG.api.curl(body()); }
  function badge(el, text, kind) {
    el.textContent = text;
    if (kind) { el.setAttribute('data-kind', kind); } else { el.removeAttribute('data-kind'); }
  }
  function syncHealth() {
    var h = TG.state.health;
    var kinds = { up: 'ok', down: 'err', simulated: 'sim', none: 'sim' };
    badge(healthBadge, 'Health · ' + (h === 'none' ? 'no backend' : h), kinds[h] || null);
  }
  function pad(n, w) { n = String(n); while (n.length < (w || 2)) { n = '0' + n; } return n; }
  function log(level, message) {
    var d = new Date();
    var ts = pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()) + '.' + pad(d.getMilliseconds(), 3);
    var line = document.createElement('div');
    line.className = 'tgm-log-line tgm-log-' + level;
    line.innerHTML = '<span class="tgm-log-ts">' + ts + '</span><span class="tgm-log-lv">' + U.esc(level.toUpperCase()) +
      '</span><span class="tgm-log-msg">' + U.esc(message) + '</span>';
    logEl.appendChild(line);
    while (logEl.children.length > 200) { logEl.removeChild(logEl.firstChild); }
    logEl.scrollTop = logEl.scrollHeight;
  }
  function showResponse(json, meta) {
    lastResponse = json;
    respEl.innerHTML = json ? highlightJson(json) : '<span class="tgm-log-ts">' + U.esc(meta) + '</span>';
    respCopy.disabled = !json;
    $('tgmWorkRespMeta').textContent = json ? 'response.json · ' + meta : 'response.json';
  }

  // ---- API base URL: saved (debounced) whenever it is a valid http(s) URL; empty = no backend
  function baseNote() {
    return TG.api.configured()
      ? 'Saved in this browser. Ping calls ' + TG.api.healthUrl() + '; Start the Work POSTs to ' + TG.api.url() + ' (proposed contract).'
      : 'No backend set: Ping and Start the Work send nothing. Use the simulated dry run.';
  }
  function saveUrl() {
    clearTimeout(urlTimer);
    if (overridden()) { return true; }
    var value = urlIn.value.trim();
    if (value.replace(/\/+$/, '') === TG.api.base()) { urlIn.removeAttribute('aria-invalid'); setMsg(urlMsg, baseNote(), null); return true; }
    var err = TG.api.setBase(value);
    if (!err) {
      urlIn.removeAttribute('aria-invalid');
      setMsg(urlMsg, baseNote(), 'ok');
      return true;
    }
    urlIn.setAttribute('aria-invalid', 'true');
    setMsg(urlMsg, err, 'err');
    return false;
  }
  U.on(urlIn, 'input', function () { clearTimeout(urlTimer); urlTimer = setTimeout(saveUrl, 400); });
  U.on(urlIn, 'change', saveUrl);
  U.on($('tgmWorkUrlReset'), 'click', function () {
    if (overridden()) { return; }
    urlIn.value = TG.api.defaultBase();
    saveUrl();
  });

  // ---- token: memory only (TG.state.token is never persisted by core)
  U.on(tokenIn, 'input', function () { TG.setState({ token: tokenIn.value.trim() }); });
  U.on(tokenShow, 'click', function () {
    var reveal = tokenIn.type === 'password';
    tokenIn.type = reveal ? 'text' : 'password';
    tokenShow.textContent = reveal ? 'Hide' : 'Show';
    tokenShow.setAttribute('aria-pressed', reveal ? 'true' : 'false');
  });

  // ---- cluster id: saved (debounced) when valid
  function saveCluster() {
    clearTimeout(clusterTimer);
    var value = clusterValue();
    if (!CLUSTER_RE.test(value)) {
      clusterIn.setAttribute('aria-invalid', 'true');
      setMsg(clusterMsg, 'Use 1–63 letters, digits, dots, dashes or underscores.', 'err');
      return false;
    }
    clusterIn.removeAttribute('aria-invalid');
    if (value !== TG.state.clusterId) { TG.setState({ clusterId: value }); setMsg(clusterMsg, 'Saved.', 'ok'); }
    return true;
  }
  U.on(clusterIn, 'input', function () { clearTimeout(clusterTimer); clusterTimer = setTimeout(saveCluster, 400); refreshCurl(); });
  U.on(clusterIn, 'change', saveCluster);

  U.on(domainsBox, 'change', function () {
    domainsMsg.textContent = selectedDomains().length ? '' : 'Select at least one domain.';
    refreshCurl();
  });

  // ---- copy helpers
  U.on($('tgmWorkFetch'), 'click', function () { copyText(TG.api.fetchSpec(body()), 'fetch() spec'); });
  U.on($('tgmWorkCurlCopy'), 'click', function () { copyText(curlEl.textContent, 'cURL command'); });
  U.on(respCopy, 'click', function () { if (lastResponse) { copyText(U.json(lastResponse), 'Response JSON'); } });
  U.on($('tgmWorkLogClear'), 'click', function () { logEl.textContent = ''; });

  // ---- health ping
  U.on(pingBtn, 'click', function () {
    if (!saveUrl()) { urlIn.focus(); return; }
    pingBtn.disabled = true;
    log('info', TG.api.configured() ? 'GET ' + TG.api.healthUrl() + ' (timeout 3 s)' : 'No backend configured: nothing is sent.');
    TG.api.ping().then(function (r) {
      if (r.ok) {
        log('ok', 'Health check passed: HTTP ' + r.status + ' in ' + r.ms + ' ms');
        TG.toast('Backend healthy · HTTP ' + r.status + ' · ' + r.ms + ' ms', 'ok');
      } else {
        log('err', 'Health check failed: ' + r.error + ' (' + r.ms + ' ms)');
        TG.toast('Ping failed: ' + r.error, 'err');
      }
    }).then(function () { pingBtn.disabled = false; });
  });

  // ---- execution (live, or simulated after a failure)
  function setRunning(on) {
    running = on;
    startBtn.disabled = on;
    simBtn.disabled = on;
    startBtn.firstChild.nodeValue = on ? 'Running… ' : 'Start the Work ';
    $('workModal').setAttribute('aria-busy', on ? 'true' : 'false');
  }

  function validate(simulated) {
    if (!simulated && !saveUrl()) { urlIn.focus(); return false; }
    if (!saveCluster()) { clusterIn.focus(); return false; }
    if (!selectedDomains().length) { domainsMsg.textContent = 'Select at least one domain.'; boxes[0].focus(); return false; }
    return true;
  }

  function run(simulated) {
    if (running || !validate(simulated)) { return; }
    var b = body();
    var endpoint = TG.api.url();
    var startedAt = Date.now();
    setRunning(true);
    badge(modeBadge, simulated ? 'Mode · simulated' : 'Mode · live', simulated ? 'sim' : 'run');
    badge(httpBadge, 'HTTP · pending', 'run');
    if (simulated) {
      log('warn', 'Dry run: simulating the backend in this page. No request is sent.');
    } else {
      log('info', 'POST ' + (endpoint || '(no backend configured: nothing is sent)'));
      log('info', 'Idempotency-Key ' + b.idempotency_key + ' · domains ' + b.domains.join(', ') + ' · cluster ' + b.cluster_id +
        (TG.state.token ? ' · Bearer ****' : '') + ' · timeout ' + TIMEOUT_MS / 1000 + ' s');
    }
    var call = simulated ? TG.api.simulate(b) : TG.api.start(b, { timeoutMs: TIMEOUT_MS });
    call.then(function (r) { finish(r, simulated, b, endpoint, startedAt); }, function (e) {
      finish({ ok: false, status: null, ms: Date.now() - startedAt, json: null, error: String((e && e.message) || e) }, simulated, b, endpoint, startedAt);
    }).then(function () { setRunning(false); });
  }

  function finish(r, simulated, b, endpoint, startedAt) {
    var mode = simulated ? 'SIMULATED' : 'LIVE';
    var httpText = r.status ? 'HTTP · ' + r.status : (/Timed out/.test(r.error || '') ? 'HTTP · timeout' : 'HTTP · no response');
    badge(httpBadge, httpText, r.ok ? (simulated ? 'sim' : 'ok') : 'err');
    showResponse(r.json, r.json ? (simulated ? 'simulated · ' : '') + r.status + ' · ' + r.ms + ' ms' : 'No response body: ' + r.error + '.');
    var job = {
      id: (r.json && typeof r.json.job_id === 'string' && r.json.job_id.slice(0, 64)) || U.id('job_', 8),
      mode: mode, status: r.ok ? 'completed' : 'failed', http: r.status || null, domains: b.domains.slice(),
      cluster: b.cluster_id, startedAt: startedAt, durationMs: r.ms,
      endpoint: simulated ? '(simulated: no request sent)' : endpoint,
      response: r.json || { error: r.error }
    };
    if (!r.ok) {
      log('err', mode + ' call failed: ' + r.error + ' after ' + r.ms + ' ms. The same Idempotency-Key will be reused on retry.');
      $('tgmWorkFallbackMsg').textContent = r.error + '. Run a simulated dry run instead: it runs in this page and is labelled SIMULATED.';
      show(banner, true);
      TG.jobs.add(job);   // a failed attempt is history too, but it is not "work completed"
      TG.toast('Live backend call failed: ' + r.error, 'err');
      focusSoon(simBtn);
      return;
    }
    if (simulated && r.json && r.json.steps) {
      r.json.steps.forEach(function (s) { log('ok', '[simulated] ' + s.name + ' · ' + s.status + ' · ' + s.duration_ms + ' ms'); });
    }
    log('ok', mode + ' job ' + job.id + ' completed · HTTP ' + r.status + ' · ' + r.ms + ' ms');
    show(banner, false);
    draftKey = U.id('idem_', 16);
    refreshCurl();
    TG.jobs.add(job);
    TG.bus.emit('work:completed', job);
    TG.toast((simulated ? 'Simulated' : 'Live') + ' work completed · ' + job.id, 'ok');
  }

  U.on(startBtn, 'click', function () { run(false); });
  U.on(simBtn, 'click', function () { run(true); });

  TG.bus.on('state:changed', function () { if (TG.modal.isOpen('workModal')) { refreshCurl(); } });
  TG.bus.on('health:changed', syncHealth);

  onOpen.workModal = function () {
    var locked = overridden();
    urlIn.value = TG.api.base();
    urlIn.readOnly = locked;
    urlIn.removeAttribute('aria-invalid');
    setMsg(urlMsg, locked ? 'Set by window.TRACEGUARD_API_URL on this page; edit that value to change it.' : baseNote(), null);
    $('tgmWorkUrlReset').hidden = locked;
    tokenIn.value = TG.state.token || '';
    clusterIn.value = TG.state.clusterId || '';
    clusterIn.removeAttribute('aria-invalid');
    setMsg(clusterMsg, '', null);
    syncHealth();
    refreshCurl();
    if (!logEl.children.length) { log('info', TG.api.configured() ? 'Ready. API base ' + TG.api.base() : 'Ready. No backend configured: simulated dry runs only.'); }
    if (!lastResponse) { showResponse(null, 'No response yet. Start the Work to see the backend reply here.'); }
    focusSoon(startBtn);
  };
})();

// ============================================================== Export: 16:9 canvas video studio
(function exporter() {
  var W = 1280;               // all drawing happens in this 1280 × 720 design space, scaled to the canvas
  var H = 720;
  var DUR = 14;
  var TRANS = 0.45;           // film-strip slide between scenes, seconds
  var TAU = Math.PI * 2;
  var RES = { 720: [1280, 720], 1080: [1920, 1080] };
  var C = { ivory: '#F6F4EE', sand: '#DDD5C7', stone: '#ECE8DF', ink: '#141413', char: '#262723',
    obs: '#2563EB', pred: '#D97706', dist: '#0D9488', inc: '#C43D2B' };
  var DOM_COLORS = [C.obs, C.pred, C.dist, C.inc];
  // Measured results only (CONTRACT.md honesty rules; RESULTS.md, Online Boutique in a kind cluster).
  var IMPACT = [
    { value: '0.569', caption: 'Test AUPRC — call-graph Transformer (vs 0.349 static SLO rule)' },
    { value: '60 s', caption: 'Median warning lead before an SLO incident (test, capped by the horizon)' },
    { value: '51', caption: 'Chaos Mesh fault episodes across 11 microservices, 8.0 h of traces' },
    { value: '67%', caption: 'Test SLO incidents warned before the breach' }
  ];
  var SCENES = [
    { start: 0, label: '00 Hero', draw: sceneHero },
    { start: 2.52, label: '01 Domains', draw: sceneDomains },
    { start: 4.9, label: '02 Signals', draw: sceneSignals },
    { start: 6.72, label: '03 Boxes', draw: sceneBoxes },
    { start: 11.2, label: '04 Start', draw: sceneStart }
  ];
  SCENES.forEach(function (s, i) { s.end = i < SCENES.length - 1 ? SCENES[i + 1].start : DUR; });

  var canvas = $('tgmExpCanvas');
  var ctx = canvas.getContext('2d');
  var HAS_LS = 'letterSpacing' in ctx;
  var scrub = $('tgmExpScrub');
  var playBtn = $('tgmExpPlay');
  var recBtn = $('tgmExpRecord');
  var cancelBtn = $('tgmExpCancel');
  var link = $('tgmExpLink');
  var msg = $('tgmExpMsg');
  var resBtns = $('tgmExpRes').querySelectorAll('[data-res]');

  var res = '720';
  var cssWidth = 0;           // measured by ResizeObserver, never inside the frame loop
  var target = 0;             // time requested by the scrubber / playback
  var shown = 0;              // time drawn; damped towards target while scrubbing
  var playing = false;
  var dirty = true;
  var raf = 0;
  var lastNow = 0;
  var rec = null;             // active recording
  var objectUrl = '';
  var lastLabel = '';
  var lastPct = -1;
  var mime = null;            // chosen recorder type; null = recording unsupported
  var cache = {};             // text measurements and wraps (design units)
  var gradients = null;
  var pxScale = 1;            // device pixels per design unit, set each frame

  // ------------------------------------------------ small drawing helpers
  function clamp(v) { return U.clamp(v, 0, 1); }
  function ease(x) { x = clamp(x); return 1 - Math.pow(1 - x, 3); }
  function easeInOut(x) { x = clamp(x); return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2; }
  function appear(lt, at, len) { return ease((lt - at) / len); }
  function font(weight, px, family) {
    var fam = family === 'mono' ? '"JetBrains Mono", ui-monospace, monospace'
      : family === 'display' ? '"Space Grotesk", Inter, sans-serif' : 'Inter, system-ui, sans-serif';
    return weight + ' ' + px + 'px ' + fam;
  }
  function spacing(px) { if (HAS_LS) { ctx.letterSpacing = px + 'px'; } }
  function text(str, x, y, f, color, align, alpha, ls) {
    ctx.font = f;
    ctx.fillStyle = color;
    ctx.textAlign = align || 'left';
    ctx.globalAlpha = alpha == null ? 1 : alpha;
    spacing(ls || 0);
    ctx.fillText(str, x, y);
  }
  function measure(str, f) {
    var key = f + '|' + str;
    if (!(key in cache)) { ctx.font = f; spacing(0); cache[key] = ctx.measureText(str).width; }
    return cache[key];
  }
  function fit(str, weight, family, maxW, maxPx) {
    return Math.min(maxPx, Math.floor(maxW / measure(str, font(weight, 100, family)) * 100));
  }
  function wrap(str, f, maxW) {
    var key = 'wrap|' + f + '|' + maxW + '|' + str;
    if (cache[key]) { return cache[key]; }
    var lines = [];
    var line = '';
    str.split(' ').forEach(function (word) {
      var next = line ? line + ' ' + word : word;
      if (line && measure(next, f) > maxW) { lines.push(line); line = word; } else { line = next; }
    });
    if (line) { lines.push(line); }
    cache[key] = lines;
    return lines;
  }
  function rr(x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }
  function rect(x, y, w, h, color, alpha) { ctx.globalAlpha = alpha == null ? 1 : alpha; ctx.fillStyle = color; ctx.fillRect(x, y, w, h); }
  function hline(x, y, w, color, alpha) { rect(x, y, w, 1, color, alpha); }
  function dot(x, y, r, color, alpha) {
    ctx.globalAlpha = alpha == null ? 1 : alpha;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, TAU);
    ctx.fill();
  }
  // Mono tag pills laid out in rows; layout is cached, drawing is cheap.
  var TAG_FONT = font(500, 10.5, 'mono');
  function tagLayout(list, maxW) {
    var key = 'tags|' + maxW + '|' + list.join('|');
    if (cache[key]) { return cache[key]; }
    var items = [];
    var x = 0;
    var y = 0;
    list.forEach(function (t) {
      var label = t.toUpperCase();
      var w = measure(label, TAG_FONT) + label.length * 0.6 + 20;
      if (x > 0 && x + w > maxW) { x = 0; y += 30; }
      items.push({ label: label, x: x, y: y, w: w });
      x += w + 6;
    });
    cache[key] = { items: items, height: y + 24 };
    return cache[key];
  }
  function drawTags(layout, x, y, stroke, color, fill, alpha) {
    layout.items.forEach(function (it) {
      rr(x + it.x, y + it.y, it.w, 24, 12);
      if (fill) { ctx.globalAlpha = alpha; ctx.fillStyle = fill; ctx.fill(); }
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = stroke;
      ctx.lineWidth = 1;
      ctx.stroke();
      text(it.label, x + it.x + 10, y + it.y + 12.5, TAG_FONT, color, 'left', alpha, 0.6);
    });
  }
  // Smoked-glass slab: soft shadow, translucent body, rim light, diagonal specular band, one pearl dot.
  // shadowBlur is costly per frame, so each size is rendered once per output scale into a sprite.
  var sprites = {};
  function glassSprite(w, h) {
    var key = w + 'x' + h + '@' + pxScale;
    if (sprites[key]) { return sprites[key]; }
    var pad = 72;
    var sprite = document.createElement('canvas');
    sprite.width = Math.ceil((w + pad * 2) * pxScale);
    sprite.height = Math.ceil((h + pad * 2) * pxScale);
    var g = sprite.getContext('2d');
    g.setTransform(pxScale, 0, 0, pxScale, (w / 2 + pad) * pxScale, (h / 2 + pad) * pxScale);
    var r = w * 0.15;
    function slab() {
      g.beginPath();
      g.moveTo(-w / 2 + r, -h / 2);
      g.arcTo(w / 2, -h / 2, w / 2, h / 2, r);
      g.arcTo(w / 2, h / 2, -w / 2, h / 2, r);
      g.arcTo(-w / 2, h / 2, -w / 2, -h / 2, r);
      g.arcTo(-w / 2, -h / 2, w / 2, -h / 2, r);
      g.closePath();
    }
    var body = g.createLinearGradient(-w / 2, -h / 2, w / 2, h / 2);
    body.addColorStop(0, 'rgba(70, 72, 66, 0.78)');
    body.addColorStop(1, 'rgba(24, 25, 22, 0.9)');
    slab();
    g.shadowColor = 'rgba(20, 20, 19, 0.28)';
    g.shadowBlur = 40 * pxScale;
    g.shadowOffsetY = 18 * pxScale;
    g.fillStyle = body;
    g.fill();
    g.shadowColor = 'transparent';
    g.save();
    g.clip();
    var spec = g.createLinearGradient(-w / 2, -h / 2, w / 2, h / 2);
    spec.addColorStop(0.18, 'rgba(255,255,255,0)');
    spec.addColorStop(0.32, 'rgba(255,255,255,0.22)');
    spec.addColorStop(0.42, 'rgba(255,255,255,0)');
    g.fillStyle = spec;
    g.fillRect(-w / 2, -h / 2, w, h);
    g.restore();
    g.lineWidth = 1.4;
    g.strokeStyle = 'rgba(255,255,255,0.6)';
    g.stroke();
    var pearl = g.createRadialGradient(0, h * 0.32, 0, 0, h * 0.32, w * 0.06);
    pearl.addColorStop(0, 'rgba(255,255,255,0.95)');
    pearl.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = pearl;
    g.beginPath();
    g.arc(0, h * 0.32, w * 0.06, 0, TAU);
    g.fill();
    sprites[key] = { canvas: sprite, w: w + pad * 2, h: h + pad * 2 };
    return sprites[key];
  }
  function glass(cx, cy, w, h, rot, alpha) {
    var s = glassSprite(w, h);
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(rot);
    ctx.globalAlpha = alpha;
    ctx.drawImage(s.canvas, -s.w / 2, -s.h / 2, s.w, s.h);
    ctx.restore();
  }
  function getGradients() {
    if (gradients) { return gradients; }
    var progress = ctx.createLinearGradient(0, 0, W, 0);
    progress.addColorStop(0, C.inc);
    progress.addColorStop(0.5, C.obs);
    progress.addColorStop(1, C.dist);
    var domain = ctx.createLinearGradient(820, 0, 1216, 0);
    [C.obs, C.pred, C.dist, C.inc].forEach(function (c, i) { domain.addColorStop(i / 3, c); });
    gradients = { progress: progress, domain: domain };
    return gradients;
  }

  // Deterministic dandelion seeds (mulberry32) so any time t always renders the same frame.
  var SEEDS = (function () {
    var a = 20261221;
    function rnd() {
      a = (a + 0x6D2B79F5) | 0;
      var t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    }
    var list = [];
    for (var i = 0; i < 56; i++) {
      list.push({ a: rnd() * TAU, r: 40 + rnd() * 90, spread: 80 + rnd() * 240, spin: (rnd() - 0.5) * 0.7,
        size: 0.7 + rnd() * 0.7, lift: rnd(), phase: rnd() * TAU });
    }
    return list;
  })();

  // ------------------------------------------------ chrome: header + progress hairline
  function header(dark, alpha) {
    if (alpha <= 0.001) { return; }
    var ink = dark ? C.ivory : C.ink;
    if (dark) { rect(0, 0, W, 56, C.char, alpha); }
    ctx.globalAlpha = alpha * 0.4;
    ctx.strokeStyle = ink;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(82, 28, 15, 0, TAU);
    ctx.stroke();
    text('TG', 80.5, 28.5, font(700, 11, 'sans'), ink, 'center', alpha, 0.2);
    dot(90.2, 32.2, 1.7, C.inc, alpha);      // the vermilion period of "TG."
    text('TRACEGUARD', 108, 28.5, font(800, 13, 'sans'), ink, 'left', alpha, 2.2);
    text('OBSERVABILITY / PREDICTIVE FAILURE DETECTION / DISTRIBUTED SYSTEMS / INCIDENT RESPONSE', 1216, 28.5,
      font(500, 9.5, 'mono'), ink, 'right', alpha * 0.55, 1.2);
    hline(0, 56, W, ink, alpha * 0.12);
  }

  // ------------------------------------------------ scene 00: split hero
  function sceneHero(lt) {
    var seam = 396;
    rect(0, 0, W, seam, C.ivory);
    rect(0, seam, W, H - seam, C.sand);
    text('00 / RELIABILITY PLATFORM', 64, 104, font(500, 11, 'mono'), C.ink, 'left', 0.55 * appear(lt, 0, 0.5), 2);
    text('FOUR DOMAINS · ONE TRACE', 1216, 104, font(500, 11, 'mono'), C.ink, 'right', 0.55 * appear(lt, 0.1, 0.5), 2);

    var word = 'TRACEGUARD';
    var px = fit(word, 900, 'sans', W - 128, 240);
    var f = font(900, px, 'sans');
    var cap = cache['cap|' + f];
    if (cap == null) { ctx.font = f; spacing(0); cap = cache['cap|' + f] = ctx.measureText('T').actualBoundingBoxAscent || px * 0.73; }
    var x0 = (W - measure(word, f)) / 2;
    var base = seam + cap / 2;          // the seam cuts the capitals through their middle
    for (var j = 0; j < word.length; j++) {
      var a = appear(lt, 0.08 + j * 0.055, 0.55);
      text(word[j], x0 + measure(word.slice(0, j), f), base + (1 - a) * cap * 0.35, f, C.inc, 'left', a, 0);
    }

    var v = appear(lt, 0.85, 0.6);
    var dy = (1 - v) * 14;
    text('Predict microservice failures before they happen.', 1216, 532 + dy, font(600, 19, 'sans'), C.ink, 'right', v);
    text('Observability, predictive detection, distributed systems', 1216, 562 + dy, font(400, 16, 'sans'), C.ink, 'right', v * 0.72);
    text('and incident response in one control plane.', 1216, 586 + dy, font(400, 16, 'sans'), C.ink, 'right', v * 0.72);

    var c = appear(lt, 1.2, 0.6);
    text('SCROLL TO TRACE', 64, 642, font(500, 10.5, 'mono'), C.ink, 'left', 0.6 * c, 2);
    rect(64, 658, 1, 22 * c, C.ink, 0.4);
    DOM_COLORS.forEach(function (col, i) { dot(1216 - (3 - i) * 16, 650, 4, col, c); });
  }

  // ------------------------------------------------ scene 01: four numbered domain lines
  function sceneDomains(lt) {
    rect(0, 0, W, H, C.ivory);
    text('01 / CORE DOMAINS', 64, 108, font(500, 11, 'mono'), C.ink, 'left', 0.55, 2);
    text('4 / 4', 1216, 108, font(500, 11, 'mono'), C.ink, 'right', 0.4, 2);
    hline(64, 128, 1152 * appear(lt, 0, 0.6), C.ink, 0.25);
    var lines = TG.domains.map(function (d) { return d.name + '.'; });
    var px = 64;
    lines.forEach(function (l) { px = Math.min(px, fit(l, 600, 'display', 1216 - 154, 64)); });
    var f = font(600, px, 'display');
    var colors = [C.obs, C.pred, C.ink, C.inc];
    lines.forEach(function (l, i) {
      var y = 205 + i * 118;
      var a = appear(lt, 0.15 + i * 0.3, 0.6);
      text(TG.domains[i].num, 64, y, font(500, 13, 'mono'), colors[i], 'left', a, 1);
      text(l, 154 + (1 - a) * 56, y, f, colors[i], 'left', a, -0.5);
      hline(64, y + 56, 1152 * a, C.ink, 0.12);
    });
  }

  // ------------------------------------------------ scene 02: signal topology, dandelion dispersal
  function sceneSignals(lt) {
    rect(0, 0, W, H, C.ivory);
    var cx = 330;
    var cy = 400;
    var d = ease(lt / 1.6);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 57, 660, H - 57);
    ctx.clip();
    // seeds: one stroked path for stems + filaments, one filled path for the dots
    ctx.globalAlpha = 0.5;
    ctx.strokeStyle = C.ink;
    ctx.lineWidth = 0.8;
    ctx.beginPath();
    var tips = [];             // filament ends, flat x,y pairs
    var bases = [];            // seed bodies, flat x,y pairs
    SEEDS.forEach(function (s) {
      var ang = s.a + s.spin * lt;
      var rad = s.r + d * s.spread;
      var x = cx + Math.cos(ang) * rad * 1.15 + d * 40;
      var y = cy + Math.sin(ang) * rad * 0.8 - d * s.lift * 110 + Math.sin(lt * 1.3 + s.phase) * 4;
      var rot = ang + Math.PI / 2 + Math.sin(lt + s.phase) * 0.3;
      var sx = Math.sin(rot);
      var sy = -Math.cos(rot);
      var tx = x + sx * 10 * s.size;
      var ty = y + sy * 10 * s.size;
      ctx.moveTo(x, y);
      ctx.lineTo(tx, ty);
      for (var k = -3; k <= 3; k++) {
        var fa = rot + k * 0.38;
        var ex = tx + Math.sin(fa) * 8 * s.size;
        var ey = ty - Math.cos(fa) * 8 * s.size;
        ctx.moveTo(tx, ty);
        ctx.lineTo(ex, ey);
        tips.push(ex, ey);
      }
      bases.push(x, y);
    });
    ctx.stroke();
    ctx.fillStyle = C.ink;
    ctx.beginPath();
    for (var i = 0; i < tips.length; i += 2) { ctx.moveTo(tips[i] + 0.8, tips[i + 1]); ctx.arc(tips[i], tips[i + 1], 0.8, 0, TAU); }
    for (var j = 0; j < bases.length; j += 2) { ctx.moveTo(bases[j] + 1.6, bases[j + 1]); ctx.arc(bases[j], bases[j + 1], 1.6, 0, TAU); }
    ctx.fill();
    // four domain beacons joined by dashed telemetry tethers
    var beacons = DOM_COLORS.map(function (col, i) {
      var ang = i * TAU / 4 + 0.4 + lt * 0.25;
      var rad = 125 + d * 70;
      return { x: cx + Math.cos(ang) * rad * 1.2 + d * 30, y: cy + Math.sin(ang) * rad * 0.85, c: col };
    });
    ctx.globalAlpha = 0.35 * d + 0.1;
    ctx.strokeStyle = C.ink;
    ctx.setLineDash([4, 6]);
    ctx.beginPath();
    beacons.forEach(function (b, i) { if (i === 0) { ctx.moveTo(b.x, b.y); } else { ctx.lineTo(b.x, b.y); } });
    ctx.closePath();
    ctx.stroke();
    ctx.setLineDash([]);
    beacons.forEach(function (b) {
      ctx.globalAlpha = 0.35;
      ctx.strokeStyle = b.c;
      ctx.beginPath();
      ctx.arc(b.x, b.y, 11, 0, TAU);
      ctx.stroke();
      dot(b.x, b.y, 5, b.c, 1);
    });
    ctx.restore();
    glass(cx, cy + Math.sin(lt * 1.4) * 5, 190, 240, -0.1 + Math.sin(lt * 0.8) * 0.03, 1);

    // right column: three sequential lines + four domain pills
    var x = 700;
    text('02 / SIGNAL TOPOLOGY', x, 150, font(500, 11, 'mono'), C.ink, 'left', 0.55, 2);
    var copy = ['One anomaly.', 'Every service traced.', 'Failure prevented.'];
    var px = fit(copy[1], 800, 'sans', 1216 - x, 56);
    copy.forEach(function (l, i) {
      var a = appear(lt, 0.2 + i * 0.26, 0.5);
      text(l, x, 240 + i * px * 1.22 + (1 - a) * 22, font(800, px, 'sans'), i === 2 ? C.inc : C.ink, 'left', a, -1);
    });
    var labels = ['OBSERVABILITY', 'PREDICTIVE', 'DISTRIBUTED', 'INCIDENT'];
    var pf = font(500, 10.5, 'mono');
    var px0 = x;
    var py = 240 + 3 * px * 1.22 + 36;
    labels.forEach(function (l, i) {
      var a = appear(lt, 0.9 + i * 0.08, 0.4);
      var w = measure(l, pf) + l.length * 0.8 + 38;
      if (px0 + w > 1216) { px0 = x; py += 38; }
      rr(px0, py, w, 30, 15);
      ctx.globalAlpha = a;
      ctx.fillStyle = '#FFFFFF';
      ctx.fill();
      ctx.strokeStyle = DOM_COLORS[i];
      ctx.lineWidth = 1;
      ctx.stroke();
      dot(px0 + 15, py + 15, 3.5, DOM_COLORS[i], a);
      text(l, px0 + 26, py + 15.5, pf, C.ink, 'left', a, 0.8);
      px0 += w + 8;
    });
  }

  // ------------------------------------------------ scene 03: accordion boxes + sand spec card
  var BOX = { x0: 64, x1: 760, y0: 172, hh: 62 };
  function boxLayout() {
    if (cache.boxLayout) { return cache.boxLayout; }
    var f = font(400, 15, 'sans');
    var width = BOX.x1 - BOX.x0 - 72 - 40;
    var items = TG.domains.map(function (d) {
      var lines = wrap(d.description, f, width);
      var tags = tagLayout(d.stack, width);
      return { lines: lines, tags: tags, height: 10 + lines.length * 22 + 14 + tags.height + 20 };
    });
    cache.boxLayout = { font: f, items: items, dh: Math.max.apply(null, items.map(function (i) { return i.height; })) };
    return cache.boxLayout;
  }
  function sceneBoxes(lt, dur) {
    rect(0, 0, W, H, C.ivory);
    var slot = dur / 4;
    var L = boxLayout();
    var opens = [0, 1, 2, 3].map(function (k) {
      var o = U.smoothstep(k * slot, k * slot + 0.4, lt);
      return k < 3 ? o * (1 - U.smoothstep((k + 1) * slot, (k + 1) * slot + 0.4, lt)) : o;
    });
    var activeIdx = 0;
    opens.forEach(function (o, k) { if (o > opens[activeIdx]) { activeIdx = k; } });

    text('03 / DOMAIN ARCHITECTURE', 64, 120, font(500, 11, 'mono'), C.ink, 'left', 0.55, 2);
    var counter = 'BOX 0' + (activeIdx + 1) + ' / 04';
    var cf = font(500, 10.5, 'mono');
    var cw = measure(counter, cf) + counter.length + 22;
    rr(BOX.x1 - cw, 107, cw, 26, 13);
    ctx.globalAlpha = 1;
    ctx.strokeStyle = 'rgba(20,20,19,0.25)';
    ctx.lineWidth = 1;
    ctx.stroke();
    text(counter, BOX.x1 - cw / 2, 120.5, cf, C.ink, 'center', 0.8, 1);

    var y = BOX.y0;
    TG.domains.forEach(function (d, k) {
      var o = opens[k];
      var item = L.items[k];
      var mid = y + BOX.hh / 2;
      hline(BOX.x0, y, BOX.x1 - BOX.x0, C.ink, 0.16);
      if (o > 0.001) { rect(BOX.x0, y, 3, BOX.hh + o * L.dh, d.color, o); }
      text(d.num, BOX.x0 + 24, mid, font(500, 12, 'mono'), d.color, 'left', 1, 1);
      text(d.short, BOX.x0 + 72, mid, font(600, 21, 'sans'), C.ink, 'left', 1, -0.2);
      // "+" rotates to "×" as the drawer opens
      ctx.save();
      ctx.translate(BOX.x1 - 24, mid);
      ctx.rotate(o * Math.PI / 4);
      ctx.globalAlpha = 0.8;
      ctx.strokeStyle = C.ink;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(-7, 0); ctx.lineTo(7, 0); ctx.moveTo(0, -7); ctx.lineTo(0, 7);
      ctx.stroke();
      ctx.restore();
      if (o > 0.001) {
        // the drawer is revealed by a clip from the top, like clip-path: inset(0 0 X% 0)
        ctx.save();
        ctx.beginPath();
        ctx.rect(BOX.x0, y + BOX.hh, BOX.x1 - BOX.x0, o * L.dh);
        ctx.clip();
        item.lines.forEach(function (line, i) {
          text(line, BOX.x0 + 72, y + BOX.hh + 14 + i * 22, L.font, C.ink, 'left', o * 0.75);
        });
        drawTags(item.tags, BOX.x0 + 72, y + BOX.hh + 14 + item.lines.length * 22 + 8, 'rgba(20,20,19,0.2)', C.ink, '#FFFFFF', o);
        ctx.restore();
      }
      y += BOX.hh + o * L.dh;
    });
    hline(BOX.x0, y, BOX.x1 - BOX.x0, C.ink, 0.16);

    // spec card, synced to the open box
    var cx = 820;
    var cy = BOX.y0;
    var cwid = 396;
    var chei = 470;
    rect(cx, cy, cwid, chei, C.sand);
    var prog = opens.reduce(function (s, o, k) { return s + U.smoothstep(k * slot, k * slot + 0.4, lt); }, 0) / 4;
    ctx.globalAlpha = 1;
    ctx.fillStyle = getGradients().domain;
    ctx.fillRect(cx, cy, cwid * prog, 3);
    var d = TG.domains[activeIdx];
    var a = clamp(opens[activeIdx] * 1.6);
    var ix = cx + 28;
    dot(ix + 4, cy + 44, 4, d.color, a);
    text(d.eyebrow.toUpperCase(), ix + 16, cy + 44.5, font(500, 10.5, 'mono'), C.ink, 'left', a * 0.7, 1.6);
    text(d.short, ix, cy + 88, font(600, 30, 'display'), C.ink, 'left', a, -0.4);
    var nameLines = wrap(d.name, font(400, 14, 'sans'), cwid - 56);
    nameLines.forEach(function (l, i) { text(l, ix, cy + 122 + i * 20, font(400, 14, 'sans'), C.ink, 'left', a * 0.7); });
    var tagsY = cy + 122 + nameLines.length * 20 + 14;
    var tl = tagLayout(d.stack, cwid - 56);
    drawTags(tl, ix, tagsY, 'rgba(20,20,19,0.25)', C.ink, null, a);
    // mini spec excerpt: the first lines of the domain's sample payload
    var codeY = tagsY + tl.height + 18;
    var codeH = cy + chei - 64 - codeY;
    rr(ix, codeY, cwid - 56, codeH, 6);
    ctx.globalAlpha = a;
    ctx.fillStyle = C.ink;
    ctx.fill();
    var codeLines = U.json(d.sampleTrace).split('\n');
    var maxLines = Math.max(0, Math.floor((codeH - 20) / 16));
    var cfm = font(400, 11, 'mono');
    for (var i = 0; i < Math.min(maxLines, codeLines.length); i++) {
      var ln = codeLines[i];
      if (ln.length > 44) { ln = ln.slice(0, 43) + '…'; }
      text(ln, ix + 14, codeY + 18 + i * 16, cfm, C.ivory, 'left', a * 0.8);
    }
    hline(ix, cy + chei - 44, cwid - 56, C.ink, 0.2);
    text('OPEN SPEC →', ix, cy + chei - 24, font(500, 10.5, 'mono'), C.ink, 'left', 0.75, 1.6);
    text(d.num + ' / 04', cx + cwid - 28, cy + chei - 24, font(500, 10.5, 'mono'), C.ink, 'right', 0.5, 1.6);
  }

  // ------------------------------------------------ scene 04: charcoal finale
  function sceneStart(lt) {
    var seam = 108;
    rect(0, 0, W, seam, C.ivory);
    var s = appear(lt, 0.1, 0.5);
    text('04 / START & GATEWAY', 64, 82, font(500, 11, 'mono'), C.ink, 'left', 0.6 * s, 2);
    dot(1216 - 118, 82, 4, C.dist, s);
    text('SYSTEM READY', 1216, 82.5, font(500, 11, 'mono'), C.ink, 'right', 0.75 * s, 2);
    rect(0, seam, 70, H - seam, C.sand);
    rect(70, seam, W - 70, H - seam, C.char);
    hline(0, seam, W, C.ink, 0.2);
    // pillar: rotated label + four domain status dots
    ctx.save();
    ctx.translate(39, H - 40);
    ctx.rotate(-Math.PI / 2);
    text('TRACEGUARD / SYSTEM READY — 04', 0, 0, font(500, 10, 'mono'), C.ink, 'left', 0.6, 2);
    ctx.restore();
    DOM_COLORS.forEach(function (c, i) { dot(35, seam + 40 + i * 20, 4, c, s); });
    glass(1000, seam, 64, 80, 0.06, appear(lt, 0, 0.6));

    var x = 134;
    var hy = 196;
    var h = appear(lt, 0.15, 0.6);
    var hf = font(800, fit('Ready to trace.', 800, 'sans', 760, 92), 'sans');
    ctx.textBaseline = 'middle';
    text('Ready to trace', x, hy + (1 - h) * 24, hf, C.ivory, 'left', h, -2);
    spacing(-2);
    var w = ctx.measureText('Ready to trace').width;   // the period sits exactly after the measured words
    text('.', x + w, hy + (1 - h) * 24, hf, C.inc, 'left', h, -2);

    var b = appear(lt, 0.4, 0.5);
    var bf = font(600, 14, 'sans');
    var bw = measure('Start TraceGuard  →', bf) + 44;
    rr(x, 262, bw, 46, 23);
    ctx.globalAlpha = b;
    ctx.fillStyle = C.inc;
    ctx.fill();
    text('Start TraceGuard  →', x + 22, 285.5, bf, '#FFFFFF', 'left', b);
    var gw = measure('Download Video', bf) + 44;
    rr(x + bw + 12, 262, gw, 46, 23);
    ctx.globalAlpha = b * 0.35;
    ctx.strokeStyle = C.ivory;
    ctx.lineWidth = 1;
    ctx.stroke();
    text('Download Video', x + bw + 34, 285.5, bf, C.ivory, 'left', b);

    var colW = (1216 - x - 3 * 24) / 4;
    var cf = font(400, 13, 'sans');
    IMPACT.forEach(function (m, i) {
      var cx = x + i * (colW + 24);
      var a = appear(lt, 0.55 + i * 0.12, 0.5);
      rect(cx, 372, colW * a, 2, DOM_COLORS[i], 1);
      text((TG.domains[i].num + ' · ' + TG.domains[i].short).toUpperCase(), cx, 398, font(500, 10, 'mono'), C.ivory, 'left', a * 0.55, 1.4);
      text(m.value, cx, 448 + (1 - a) * 12, font(600, 46, 'display'), C.ivory, 'left', a, -1);
      wrap(m.caption, cf, colW - 12).forEach(function (l, j) {
        text(l, cx, 500 + j * 19, cf, C.ivory, 'left', a * 0.68);
      });
    });
    text('Measured on Online Boutique in a local kind cluster · see RESULTS.md', x, 650, font(400, 12, 'sans'), C.ivory, 'left', 0.45 * appear(lt, 1, 0.5));
  }

  // ------------------------------------------------ frame composition
  function sceneIndex(t) {
    for (var i = SCENES.length - 1; i > 0; i--) { if (t >= SCENES[i].start) { return i; } }
    return 0;
  }
  function paint(i, t, dy) {
    var s = SCENES[i];
    ctx.save();
    ctx.translate(0, dy);
    s.draw(t - s.start, s.end - s.start);
    ctx.restore();
  }
  function render(t) {
    pxScale = canvas.width / W;
    ctx.setTransform(pxScale, 0, 0, pxScale, 0, 0);
    ctx.globalAlpha = 1;
    ctx.textBaseline = 'middle';
    ctx.setLineDash([]);
    var i = sceneIndex(t);
    var k = i > 0 ? (t - SCENES[i].start) / TRANS : 1;
    if (k < 1) {
      var e = easeInOut(k);
      paint(i - 1, t, -e * H);
      paint(i, t, (1 - e) * H);
    } else {
      paint(i, t, 0);
    }
    var dark = i === 4 ? easeInOut(k) : 0;
    header(false, 1 - dark);
    header(true, dark);
    ctx.globalAlpha = 1;
    ctx.fillStyle = getGradients().progress;
    ctx.fillRect(0, 0, W * clamp(t / DUR), 3);
  }
  // First draws of big glyphs and the glass sprite cost a few hundred ms once. Paying that up front
  // keeps a real-time recording free of frozen frames.
  function warmUp() {
    [0.6, 1.8, 3.6, 5.6, 6.9, 8.2, 11.4, 12.8, DUR].forEach(render);
    dirty = true;
  }
  function chapterLabel(t) {
    var i = sceneIndex(t);
    if (i !== 3) { return SCENES[i].label; }
    var box = Math.min(3, Math.floor((t - SCENES[3].start) / ((SCENES[3].end - SCENES[3].start) / 4)));
    return '03 Box ' + (box + 1) + '/4';
  }

  // ------------------------------------------------ preview UI
  function syncUi(t) {
    var time = U.fmtTime(t);
    $('tgmExpTime').textContent = time + ' / ' + U.fmtTime(DUR);
    scrub.setAttribute('aria-valuetext', time);
    if (playing || rec) { scrub.value = t.toFixed(2); }
    var label = chapterLabel(t);
    if (label !== lastLabel) { lastLabel = label; $('tgmExpChapter').textContent = label; }
  }
  function setPlaying(on) {
    playing = on;
    $('tgmExpIcoPlay').hidden = on;
    $('tgmExpIcoPause').hidden = !on;
    playBtn.setAttribute('aria-label', on ? 'Pause preview' : 'Play preview');
  }
  function setProgress(p) {
    var pct = Math.floor(p * 100);
    if (pct === lastPct) { return; }
    lastPct = pct;
    $('tgmExpFill').style.transform = 'scaleX(' + p.toFixed(3) + ')';
    $('tgmExpPct').textContent = pct + '%';
    $('tgmExpMeter').setAttribute('aria-valuenow', String(pct));
  }
  function status(text, kind) { setMsg(msg, text, kind); }

  // The preview backing store follows the displayed size (capped by DPR and the chosen resolution);
  // a recording always renders at the exact output resolution.
  function previewSize() {
    var out = RES[res];
    var w = cssWidth ? Math.min(out[0], Math.max(480, Math.round(cssWidth * U.dpr()))) : out[0];
    return [w, Math.round(w * 9 / 16)];
  }
  function setBacking(size) {
    if (canvas.width !== size[0] || canvas.height !== size[1]) {
      canvas.width = size[0];
      canvas.height = size[1];
      gradients = null;
      sprites = {};
    }
    dirty = true;
  }
  if (typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(function (entries) {
      cssWidth = entries[0].contentRect.width;
      if (!rec && cssWidth) { setBacking(previewSize()); }
    }).observe($('tgmExpScreen'));
  }

  function frame(now) {
    raf = requestAnimationFrame(frame);
    var dt = Math.min(0.05, Math.max(0, (now - lastNow) / 1000));
    lastNow = now;
    if (rec) {
      target = shown = Math.min(DUR, (now - rec.t0) / 1000);
      dirty = true;
    } else if (playing) {
      target = Math.min(DUR, target + dt);
      shown = target;
      if (target >= DUR) { setPlaying(false); }
      dirty = true;
    } else if (Math.abs(target - shown) > 0.0005) {
      shown = U.damp(shown, target, 22, dt);     // smooth scrubbing
      if (Math.abs(target - shown) < 0.002) { shown = target; }
      dirty = true;
    }
    if (!dirty) { return; }
    dirty = false;
    render(shown);
    syncUi(shown);
    if (rec) {
      setProgress(shown / DUR);
      if (shown >= DUR && !rec.stopping) {
        rec.stopping = true;
        setTimeout(function () { if (rec && rec.mr.state !== 'inactive') { rec.mr.stop(); } }, 150);   // let the last frame land
      }
    }
  }

  U.on(playBtn, 'click', function () {
    if (rec) { return; }
    if (!playing && target >= DUR) { target = shown = 0; }
    setPlaying(!playing);
    dirty = true;
  });
  U.on(scrub, 'input', function () {
    if (rec) { return; }
    setPlaying(false);
    target = U.clamp(parseFloat(scrub.value) || 0, 0, DUR);
    dirty = true;
  });
  U.on($('tgmExpRes'), 'click', function (e) {
    var btn = e.target.closest('[data-res]');
    if (!btn || rec) { return; }
    res = btn.getAttribute('data-res');
    for (var i = 0; i < resBtns.length; i++) { resBtns[i].setAttribute('aria-checked', resBtns[i] === btn ? 'true' : 'false'); }
    $('tgmExpSize').textContent = RES[res][0] + ' × ' + RES[res][1];
    setBacking(previewSize());
  });
  U.on($('tgmExpRes'), 'keydown', function (e) {
    if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].indexOf(e.key) < 0 || rec) { return; }
    e.preventDefault();
    var next = res === '720' ? resBtns[1] : resBtns[0];
    next.click();
    next.focus();
  });

  // ------------------------------------------------ recording
  function pickMime() {
    if (typeof MediaRecorder === 'undefined' || typeof canvas.captureStream !== 'function') { return null; }
    var types = ['video/mp4;codecs=avc1', 'video/mp4', 'video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'];
    if (typeof MediaRecorder.isTypeSupported !== 'function') { return ''; }
    for (var i = 0; i < types.length; i++) { if (MediaRecorder.isTypeSupported(types[i])) { return types[i]; } }
    return '';                 // recorder exists but names no known type: let the browser choose
  }
  function formatName(type) {
    if (!type) { return 'browser default'; }
    if (type.indexOf('mp4') >= 0) { return 'MP4 · H.264'; }
    return 'WebM' + (type.indexOf('vp9') >= 0 ? ' · VP9' : type.indexOf('vp8') >= 0 ? ' · VP8' : '');
  }
  function setRecordingUi(on) {
    recBtn.disabled = on || mime === null;
    show(cancelBtn, on);
    show($('tgmExpRec'), on);
    playBtn.disabled = on;
    scrub.disabled = on;
    for (var i = 0; i < resBtns.length; i++) { resBtns[i].disabled = on; }
  }

  function startRecording() {
    if (rec || mime === null) { return; }
    setPlaying(false);
    setBacking(RES[res]);
    warmUp();
    render(0);
    var stream;
    var mr;
    try {
      stream = canvas.captureStream(30);
      var opts = { videoBitsPerSecond: res === '1080' ? 10000000 : 6000000 };
      if (mime) { opts.mimeType = mime; }
      mr = new MediaRecorder(stream, opts);
    } catch (e) {
      if (stream) { stream.getTracks().forEach(function (tr) { tr.stop(); }); }
      setBacking(previewSize());
      status('This browser could not start a recording (' + ((e && e.message) || e) + '). The preview still works.', 'err');
      return;
    }
    rec = { mr: mr, stream: stream, chunks: [], cancelled: false, stopping: false, res: res,
      type: (mr.mimeType || mime || 'video/webm').split(';')[0], t0: performance.now() };
    mr.ondataavailable = function (e) { if (rec && e.data && e.data.size) { rec.chunks.push(e.data); } };
    mr.onstop = finishRecording;
    mr.onerror = function (e) {
      status('Recording failed: ' + ((e && e.error && e.error.message) || 'recorder error') + '.', 'err');
      if (rec) { rec.cancelled = true; }
    };
    lastPct = -1;
    setProgress(0);
    show(link, false);
    setRecordingUi(true);
    status('Recording ' + rec.res + 'p ' + formatName(rec.type) + ' in real time…', null);
    mr.start(250);
    rec.t0 = performance.now();
    dirty = true;
  }

  function cancelRecording(reason) {
    if (!rec) { return; }
    rec.cancelled = true;
    rec.reason = reason;
    if (rec.mr.state !== 'inactive') { rec.mr.stop(); } else { finishRecording(); }
  }

  function finishRecording() {
    var r = rec;
    if (!r) { return; }
    rec = null;
    r.stream.getTracks().forEach(function (tr) { tr.stop(); });
    setRecordingUi(false);
    setBacking(previewSize());
    if (r.cancelled) {
      lastPct = -1;
      setProgress(0);
      if (msg.getAttribute('data-kind') !== 'err') { status(r.reason === 'closed' ? 'Recording stopped when the studio closed.' : 'Recording cancelled. Nothing was saved.', null); }
      return;
    }
    var blob = new Blob(r.chunks, { type: r.type });
    if (!blob.size) { status('The browser produced an empty file. Try the other resolution or another browser.', 'err'); return; }
    if (objectUrl) { URL.revokeObjectURL(objectUrl); }
    objectUrl = URL.createObjectURL(blob);
    var name = 'traceguard-reel-' + r.res + 'p.' + (r.type.indexOf('mp4') >= 0 ? 'mp4' : 'webm');
    link.href = objectUrl;
    link.download = name;
    link.textContent = 'Download file · ' + name + ' · ' + (blob.size / 1048576).toFixed(1) + ' MB';
    show(link, true);
    setProgress(1);
    link.click();
    status('Saved ' + name + '. If the download did not start, use the link below.', 'ok');
    TG.toast('Video exported: ' + name, 'ok');
  }

  U.on(recBtn, 'click', startRecording);
  U.on(cancelBtn, 'click', function () { cancelRecording('user'); });

  // ------------------------------------------------ lifecycle: render only while the studio is open
  var fontsReady = false;
  function ensureFonts() {
    if (fontsReady || !document.fonts || !document.fonts.load) { return; }
    var faces = ['900 100px Inter', '800 60px Inter', '600 20px Inter', '400 15px Inter', '600 40px "Space Grotesk"', '500 11px "JetBrains Mono"'];
    Promise.all(faces.map(function (f) { return document.fonts.load(f); })).then(function () {
      fontsReady = true;
      cache = {};             // re-measure with the real faces
      if (raf && !rec) { setTimeout(function () { if (raf && !rec) { warmUp(); } }, 350); }
      dirty = true;
    }, function () { fontsReady = true; });
  }

  onOpen.exportModal = function () {
    TG.loop.suspend('export');
    ensureFonts();
    mime = pickMime();
    $('tgmExpFormat').textContent = mime === null ? 'not supported' : formatName(mime);
    recBtn.disabled = mime === null;
    if (mime === null) {
      status('Recording needs MediaRecorder and canvas.captureStream, which this browser does not provide. The preview still works.', 'err');
    }
    dirty = true;
    if (!raf) { lastNow = performance.now(); raf = requestAnimationFrame(frame); }
  };
  onClose.exportModal = function () {
    cancelRecording('closed');
    setPlaying(false);
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    TG.loop.resume('export');
  };
})();
})();
