// Console view 06 · Live TraceGuard (47-live.js).
//   LIVE_MODE=mock (default): API and agent are answered by request interception with known
//     payloads (including HTML in names, to prove escaping), so every assertion is exact.
//   LIVE_MODE=real: talks to the services actually running on localhost:8000 / :8001.
// Run (serve the page over http, e.g. the split build on :5173):
//   node smoke.js --url http://localhost:5173/ --widths 1440,390 --fractions 0 --steps steps-live.js
module.exports = async (page, h, width) => {
  const ev = (fn, ...a) => page.evaluate(fn, ...a);
  const ok = (m) => console.log(`[${width}]   ok  ${m}`);
  const assert = (c, m) => { if (!c) throw new Error('ASSERT: ' + m); ok(m); };
  const MODE = process.env.LIVE_MODE || 'mock';
  const API = 'http://localhost:8000', AGENT = 'http://localhost:8001';
  const waitFor = async (fn, ms, label) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { if (await ev(fn)) { return true; } await h.wait(200); }
    throw new Error('timeout: ' + label);
  };

  // reset saved URLs from earlier runs on this origin (localStorage is shared between widths)
  await ev(() => { localStorage.removeItem('traceguard.apiBase'); localStorage.removeItem('traceguard.agentBase'); });
  await ev(() => { TG.setState({ apiUrl: null }); TG.agent.setBase(''); });
  // Defaults: config.json apiBaseUrl/agentBaseUrl when present ('' = none), else localhost on a local page.
  const defaults = await ev(() => {
    const local = location.protocol === 'file:' || /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
    const want = (cfg, port) => (cfg !== null ? cfg : (local ? 'http://localhost:' + port : ''));
    return { ok: TG.api.base() === want(TG.api.configBase, 8000) && TG.agent.base() === want(TG.agent.configBase, 8001),
      api: TG.api.base(), agent: TG.agent.base() };
  });
  assert(defaults.ok, 'default bases follow config.json / local page: API ' + JSON.stringify(defaults.api) + ', agent ' + JSON.stringify(defaults.agent));
  // point the page at the local services (mocked below, or really running with LIVE_MODE=real)
  await ev((a, g) => { TG.api.setBase(a); TG.agent.setBase(g); }, API, AGENT);
  assert(await ev(() => TG.api.base() === 'http://localhost:8000' && TG.agent.base() === 'http://localhost:8001'), 'bases set to API :8000, agent :8001');

  if (MODE === 'real') {
    await ev(() => TG.openConsole('live'));
    await waitFor(() => TG.live.state().api.state === 'ok' && TG.live.state().agent.state === 'ok', 20000, 'real API + agent connected');
    const s = await ev(() => {
      const L = TG.live.state();
      return { p: L.api.predict.failure_probability, rows: document.querySelectorAll('#tgcLvServices tr').length,
        kpi: document.querySelector('#tgcLvKpis .tgc-kpi div:nth-child(2)').textContent, hist: L.api.history.length,
        inc: L.agent.incidents.length, badge: document.getElementById('tgcLiveBadge').textContent,
        spark: !!document.querySelector('#tgcLvSpark svg path') };
    });
    assert(typeof s.p === 'number', 'real /predict failure_probability = ' + s.p);
    assert(/%$/.test(s.kpi), 'KPI shows the real probability: ' + s.kpi);
    assert(s.rows >= 10, 'services table has ' + s.rows + ' real services');
    assert(s.hist > 1 && s.spark, 'risk chart drawn from ' + s.hist + ' real windows');
    assert(s.badge === 'live', 'nav badge says live');
    ok('agent incidents listed: ' + s.inc);
    if (s.inc) {
      await waitFor(() => !!document.querySelector('#tgcLvBrief .tgc-k') && /Incident brief · /.test(document.getElementById('tgcLvBrief').textContent) && !/Loading/.test(document.getElementById('tgcLvBrief').textContent), 10000, 'brief');
      const b = await ev(() => document.getElementById('tgcLvBrief').textContent);
      assert(/planner/i.test(b) || /not written a brief/.test(b), 'brief panel shows the planner label or explains why there is no brief');
    }
    await ev(() => TG.consoleApp.close());
    return;
  }

  // ---------------------------------------------------------------- mocked backend
  const XSS = '<img src=x onerror="window.__lvXss=1">';
  const now = Math.floor(Date.now() / 1000);
  const predict = {
    window_start: now, mode: 'model', model_version: 'e3a8997c54b7abcd', failure_probability: 0.4213, risk_ratio: 2.37,
    alert: true, threshold: 0.1777, incident_id: 'inc-123', estimated_seconds_to_failure: 41.6, horizon_s: 60,
    service_risk: { frontend: 0.2, productcatalogservice: 6.5, ['ads' + XSS]: 1.1 },
    service_p95_ms: { frontend: 180.4, productcatalogservice: 812.2 },
    suspects: [{ service: 'productcatalogservice', score: 6.5, signal: 'srv_p95' }, { service: 'frontend', score: 0.2, signal: 'in_p95' }],
    ranking_rule: 'call-path', frontend_p99_ms: 1310.2, frontend_error_rate: 0.012, frontend_rps: 7.9, slo_breach_now: true,
    mitigation: { service: 'productcatalogservice', symptom: 'latency', suggestion: 'Scale productcatalogservice ' + XSS }
  };
  const history = { items: Array.from({ length: 30 }, (_, i) => ({ window_start: now - (30 - i) * 10, risk_ratio: i / 12, alert: i / 12 >= 1 })) };
  const brief = {
    incident_id: 'inc-123', planner: 'deterministic', severity: 'SEV2',
    summary: { text: 'frontend p99 rising ' + XSS, evidence: ['metric:traceguard_frontend_p99_ms'] },
    likely_root_cause: { service: 'productcatalogservice', claims: [{ text: 'p95 inside productcatalogservice is 4x normal', evidence: ['metric:p95'] }] },
    recommended_actions: [{ action: 'scale_service', service: 'productcatalogservice', replicas: 3, reason: 'more capacity', evidence: [] }],
    evidence: [{ id: 'e1' }, { id: 'e2' }], removed_claims: [{ where: 'summary', text: 'x', reason: 'no evidence' }], notes: []
  };
  const incident = { id: 'inc-123', status: 'briefed', planner: 'deterministic', opened_at: now - 90, brief };
  const state = { approvals: [{ id: 7, incident_id: 'inc-123', action: 'scale_service', args: { service: 'productcatalogservice', replicas: 3 }, reason: 'capacity', status: 'pending' }],
    tasks: [{ id: 3, incident_id: 'inc-123', title: 'Write the postmortem', team: 'sre', owner: 'on-call', due_at: now + 3600, status: 'open' }],
    posts: [], failApi: false, apiCalls: 0 };

  await page.setRequestInterception(true);
  const handler = (req) => {
    const u = req.url();
    if (!u.startsWith(API) && !u.startsWith(AGENT)) { req.continue(); return; }
    const cors = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': 'Authorization, Content-Type, X-Request-ID', 'Access-Control-Allow-Methods': 'GET, POST, OPTIONS' };
    if (req.method() === 'OPTIONS') { req.respond({ status: 204, headers: cors }); return; }
    const json = (body, status) => req.respond({ status: status || 200, headers: cors, contentType: 'application/json', body: JSON.stringify(body) });
    const path = u.replace(/^https?:\/\/[^/]+/, '');
    if (u.startsWith(API)) {
      state.apiCalls++;
      if (state.failApi) { req.respond({ status: 502, headers: cors, body: 'bad gateway' }); return; }
      if (path === '/predict') { return json(predict); }
      if (path === '/health') { return json({ status: 'ok' }); }
      if (path === '/history') { return json(history); }
      return json({ detail: 'not found' }, 404);
    }
    if (req.method() === 'POST') {
      state.posts.push({ path, rid: req.headers()['x-request-id'] });
      const m = path.match(/^\/approvals\/(\d+)\/(approve|reject)$/);
      if (m) { const a = state.approvals.find((x) => x.id === +m[1]); if (!a) { return json({ detail: 'approval is approved; cannot approve it' }, 409); } state.approvals = state.approvals.filter((x) => x !== a); return json({ ...a, status: m[2] === 'approve' ? 'approved' : 'rejected' }); }
      const t = path.match(/^\/tasks\/(\d+)\/done$/);
      if (t) { state.tasks = state.tasks.filter((x) => x.id !== +t[1]); return json({ id: +t[1], status: 'done' }); }
      return json({ detail: 'not found' }, 404);
    }
    if (path.startsWith('/incidents?')) { return json([incident]); }
    if (path === '/incidents/inc-123') { return json({ ...incident, audit: [{}, {}, {}], approvals: state.approvals, tasks: state.tasks, notifications: [] }); }
    if (path.startsWith('/approvals')) { return json(state.approvals); }
    if (path.startsWith('/tasks')) { return json(state.tasks); }
    return json({ detail: 'not found' }, 404);
  };
  page.on('request', handler);
  let dialogs = 0;
  const onDialog = async (d) => { dialogs++; await d.accept(); };
  page.on('dialog', onDialog);

  try {
    // 1. open the view: everything renders from the mocked services
    await ev(() => TG.openConsole('live'));
    await waitFor(() => TG.live.state().api.state === 'ok' && TG.live.state().agent.state === 'ok', 10000, 'mock API + agent connected');
    await waitFor(() => /Incident brief · inc-123/.test(document.getElementById('tgcLvBrief').textContent) && /Deterministic planner/.test(document.getElementById('tgcLvBrief').textContent), 8000, 'brief rendered');
    const r = await ev(() => ({
      title: document.getElementById('tgcTitle').textContent,
      kpis: [...document.querySelectorAll('#tgcLvKpis .tgc-kpi')].map((k) => k.textContent),
      svc: [...document.querySelectorAll('#tgcLvServices tr')].map((t) => t.cells[0].textContent),
      spark: document.querySelectorAll('#tgcLvSpark circle').length,
      inc: document.querySelector('#tgcLiveIncidents tr').textContent,
      brief: document.getElementById('tgcLvBrief').textContent,
      appr: document.getElementById('tgcLvApprovals').textContent,
      tasks: document.getElementById('tgcLvTasks').textContent,
      sugg: document.getElementById('tgcLvSuspects').textContent,
      badge: document.getElementById('tgcLiveBadge').textContent,
      xss: window.__lvXss === 1, imgs: document.querySelectorAll('#tgcViewLive img').length
    }));
    assert(r.title === 'Live TraceGuard', 'header title is Live TraceGuard');
    assert(r.kpis.length === 4 && /42\.1%/.test(r.kpis[0]) && /ALERT/.test(r.kpis[1]) && /1\.31 s/.test(r.kpis[2]), 'KPIs show the API values (42.1%, ALERT, 1.31 s)');
    assert(r.svc[0] === 'productcatalogservice' && r.svc.length === 3, 'services sorted by abnormality');
    assert(r.spark > 0, 'risk chart marks alert windows');
    assert(/inc-123/.test(r.inc) && /SEV2/.test(r.inc) && /Deterministic/.test(r.inc) && !/LLM/.test(r.inc), 'incident row shows id, severity and the deterministic-planner label (never LLM)');
    assert(!/LLM planner \(Claude\)/.test(r.brief), 'a deterministic brief is never labelled as an LLM result');
    assert(/Claims removed\s*1/.test(r.brief) && /Audit steps\s*3/.test(r.brief), 'brief shows removed claims and audit steps');
    assert(/scale_service/.test(r.appr) && /Write the postmortem/.test(r.tasks), 'approvals and tasks listed');
    assert(/a suggestion, not tested/.test(r.sugg), 'mitigation is labelled as an untested suggestion');
    assert(r.badge === 'live', 'nav badge says live');
    assert(!r.xss && r.imgs === 0, 'HTML from the backend is shown as text (no injected <img>, no handler ran)');

    // 2. approve: confirm dialog, one POST with a request id, list refreshes
    await ev(() => document.querySelector('[data-lv-approve="7"]').click());
    await waitFor(() => !document.querySelector('[data-lv-approve="7"]'), 8000, 'approval removed after decision');
    assert(dialogs === 1, 'approving asked for confirmation first');
    const ap = state.posts.filter((p) => p.path === '/approvals/7/approve');
    assert(ap.length === 1 && /^[0-9a-f]{32}$/.test(ap[0].rid || ''), 'exactly one approve POST, with an X-Request-ID');

    // 3. task done
    await ev(() => document.querySelector('[data-lv-done="3"]').click());
    await waitFor(() => /No open tasks/.test(document.getElementById('tgcLvTasks').textContent), 8000, 'task removed');
    ok('task marked done via POST /tasks/3/done');

    // 4. API failure: reads retry, then the breaker pauses calls; panels empty, never invented
    state.failApi = true;
    const before = state.apiCalls;
    await ev(() => TG.live.poll());
    await waitFor(() => TG.live.state().api.state === 'down', 15000, 'API marked down');
    const afterFirst = state.apiCalls - before;
    assert(afterFirst >= 3, 'failed reads were retried (' + afterFirst + ' API requests in one poll)');
    const down = await ev(() => ({ kpi: document.getElementById('tgcLvKpis').textContent, err: document.getElementById('tgcLvAgentErr').textContent }));
    assert(/did not answer/.test(down.kpi) && /HTTP 502/.test(down.err), 'API outage shown as such, with the HTTP status');
    await ev(() => TG.live.poll()); await h.wait(300);
    await ev(() => TG.live.poll()); await h.wait(300);
    const paused = await ev(() => TG.live.state().api.error);
    ok('after repeated failures: ' + paused);
    state.failApi = false;
    await ev(() => document.querySelector('[data-lv="refresh"]').click());
    await waitFor(() => TG.live.state().api.state === 'ok', 10000, 'API recovers after Refresh');
    ok('Refresh resets the breaker and reconnects');

    // 5. agent URL validation and the "not configured" state
    await ev(() => { const i = document.getElementById('tgcLvAgentInput'); i.value = 'javascript:alert(1)'; i.dispatchEvent(new Event('input')); document.getElementById('tgcLvAgentForm').requestSubmit(); });
    await h.wait(200);
    assert(/full http/.test(await ev(() => document.getElementById('tgcLvAgentErr').textContent)), 'a non-http agent URL is rejected');
    await ev(() => TG.setState({ apiUrl: null }));
    await ev(() => { window.TRACEGUARD_API_URL = ''; });
    // simulate a hosted page with nothing configured
    await ev(() => { TG.api.configBase = ''; TG.agent.configBase = ''; TG.agent.setBase(''); });
    await ev(() => TG.live.poll()); await h.wait(500);
    const none = await ev(() => ({ a: TG.live.state().api.state, g: TG.live.state().agent.state }));
    // a local page falls back to localhost, so configBase '' means "explicitly none"
    assert(none.a === 'none' && none.g === 'none', 'with no API/agent configured, nothing is called and the view says so');
    await ev(() => { TG.api.configBase = null; TG.agent.configBase = null; });
    await ev(() => TG.consoleApp.close());
  } finally {
    page.off('request', handler);
    page.off('dialog', onDialog);
    await page.setRequestInterception(false);
    // Step 4 makes the mocked API answer 502 on purpose: drop that expected console entry.
    const before = h.errors.length;
    for (let i = h.errors.length - 1; i >= 0; i--) { if (/status of 502 \(Bad Gateway\)/.test(h.errors[i])) { h.errors.splice(i, 1); } }
    ok(`filtered ${before - h.errors.length} expected 502 entries`);
  }
};
