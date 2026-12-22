// Console e2e: opens #tgSystemApp, screenshots every view and clicks every control.
// The health endpoint is mocked so "Test Health Ping" gets a real 200 without a backend.
const assert = (cond, msg) => { if (!cond) throw new Error('ASSERT: ' + msg); };

module.exports = async (page, h, width) => {
  const mobile = width < 1024;
  await page.setRequestInterception(true);
  page.on('request', (req) => {
    if (req.url() === 'http://localhost:8000/healthz') {
      req.respond({ status: 200, contentType: 'application/json', headers: { 'Access-Control-Allow-Origin': '*' }, body: '{"status":"ok"}' });
    } else { req.continue(); }
  });

  // DOM click (regions re-render every tick, and toasts may overlap targets at 390 px).
  const click = async (sel) => {
    const ok = await page.evaluate((s) => { const el = document.querySelector(s); if (!el || el.disabled) return false; el.click(); return true; }, sel);
    assert(ok, 'missing or disabled control: ' + sel);
    await h.wait(140);
  };
  const evalq = (fn, ...a) => page.evaluate(fn, ...a);
  // Poll a page predicate (renders land on the next animation frame).
  const waitFor = async (fn, msg, arg) => {
    for (let i = 0; i < 40; i++) { if (await page.evaluate(fn, arg)) return; await h.wait(50); }
    throw new Error('ASSERT (timeout): ' + msg);
  };
  const pageOverflow = () => evalq(() => {
    const de = document.documentElement, m = document.getElementById('tgcMain');
    return { doc: de.scrollWidth - de.clientWidth, main: m.scrollWidth - m.clientWidth };
  });
  const checkOverflow = async (tag) => {
    const o = await pageOverflow();
    assert(o.doc <= 0 && o.main <= 0, `${tag}: horizontal overflow ${JSON.stringify(o)}`);
  };
  const go = async (view) => {
    if (mobile) { await click('#tgcToggle'); await h.wait(350); }
    await click(`#tgcNavList [data-view="${view}"]`);
    await h.wait(450);
    const shown = await evalq((v) => !document.querySelector(`#tgcNavList [data-view="${v}"]`).closest('li') ||
      document.querySelector(`#tgcNavList [data-view="${v}"]`).getAttribute('aria-current') === 'page', view);
    assert(shown, 'nav did not activate ' + view);
  };

  // Open + contract checks
  await evalq(() => TG.openConsole('overview'));
  await h.wait(900);
  const st = await evalq(() => ({
    open: TG.consoleApp.isOpen(), html: document.documentElement.classList.contains('tg-console-open'),
    loop: TG.loop.active(), hidden: document.getElementById('tgSystemApp').classList.contains('hidden')
  }));
  assert(st.open && st.html && !st.loop && !st.hidden, 'open state ' + JSON.stringify(st));
  await h.shot('c-overview');
  await checkOverflow('overview');

  // Command bar: ranges, live toggle
  for (const r of ['15m', '6h', '24h', '1h']) { await click(`#tgcRange [data-range="${r}"]`); }
  await click('#tgcLive'); await waitFor(() => document.getElementById('tgcLiveLabel').textContent === 'Paused', 'pause');
  await click('#tgcLive'); await waitFor(() => document.getElementById('tgcLiveLabel').textContent === 'Streaming', 'streaming');

  // KPI cards jump to views, then back
  for (const v of ['obs', 'pred', 'dist', 'inc']) {
    await click(`#tgcKpis [data-view="${v}"]`);
    assert(await evalq((v) => !document.getElementById({ obs: 'tgcViewObs', pred: 'tgcViewPred', dist: 'tgcViewDist', inc: 'tgcViewInc' }[v]).hidden, v), 'kpi ' + v);
    await go('overview');
  }

  // Chaos lab
  await click('#tgcChaos [data-fault="db"]');
  await h.wait(2900);
  await h.shot('c-overview-db');
  await click('#tgcChaos [data-fault="retry"]');
  await click('#tgcChaos [data-fault="az"]');
  await h.wait(1500);
  const incCount = await evalq(() => document.getElementById('tgcIncBadge').textContent);
  assert(+incCount >= 3, 'incident badge after faults: ' + incCount);
  await h.shot('c-overview-faults');
  await click('#tgcChaos [data-fault="restore"]');
  if (mobile) { await click('#tgcToggle'); await h.wait(350); }
  await click('[data-act="fault-random"]');   // rail footer button
  await h.wait(300);
  if (mobile) { await page.keyboard.press('Escape'); await h.wait(350); }

  // Observability
  await go('obs');
  await h.wait(600);
  for (const id of ['edge-gateway', 'auth-svc', 'pricing-engine', 'payment-db-primary', 'notification-q', 'payment-replica-03', 'checkout-svc']) {
    await evalq((id) => document.querySelector(`#tgcTopoG [data-node="${id}"]`).dispatchEvent(new MouseEvent('click', { bubbles: true })), id);
    await h.wait(60);
  }
  for (let i = 0; i < 5; i++) { await click(`#tgcWaterfall [data-span="${i}"]`); }
  await waitFor(() => JSON.parse(document.getElementById('tgcSpanJson').textContent).name === 'SELECT payment_intents', 'inspector synced to span 4');
  await click('[data-act="resample"]');
  await click('#tgcSvcCard [data-act="spike"]');
  await h.wait(1800);
  await h.shot('c-obs');
  await checkOverflow('obs');

  // Predictive
  await go('pred');
  for (const hz of ['15', '60', '30']) { await click(`#tgcHorizon [data-h="${hz}"]`); }
  await evalq(() => document.querySelector('#tgcRiskQueue [data-act="focus"]').click());
  await h.wait(200);
  await evalq(() => document.querySelector('#tgcRiskQueue [data-act="focus"]').click());
  const target = await evalq(() => document.querySelector('#tgcRiskQueue [data-act="isolate"]').getAttribute('data-svc'));
  await evalq(() => document.querySelector('#tgcRiskQueue [data-act="isolate"]').click());
  await h.wait(500);
  await h.shot('c-pred');
  await checkOverflow('pred');

  // Distributed: breaker OPEN from isolate must be reflected here
  await go('dist');
  await waitFor((id) => { const b = document.querySelector(`[data-breaker="${id}"][data-state="OPEN"]`); return b && b.getAttribute('aria-pressed') === 'true'; },
    'isolate of ' + target + ' synced to breaker table', target);
  await evalq(() => document.querySelector('[data-breaker="checkout-svc"][data-state="HALF-OPEN"]').click());
  await h.wait(200);
  await evalq(() => document.querySelector('[data-breaker="pricing-engine"][data-state="OPEN"]').click());
  await h.wait(200);
  await evalq(() => document.querySelector('[data-breaker="pricing-engine"][data-state="CLOSED"]').click());
  await evalq(() => {
    const set = (id, v) => { const el = document.getElementById(id); el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); };
    set('tgcRetryCap', 40); set('tgcDeadline', 1000);
  });
  await waitFor(() => /High risk/i.test(document.getElementById('tgcBpOut').textContent), 'storm guard HIGH RISK at 40% / 1000 ms');
  await evalq(() => {
    const set = (id, v) => { const el = document.getElementById(id); el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); };
    set('tgcRetryCap', 4); set('tgcDeadline', 200);
  });
  await waitFor(() => /Damped/i.test(document.getElementById('tgcBpOut').textContent), 'storm guard DAMPED at 4% / 200 ms');
  await h.shot('c-dist');
  await checkOverflow('dist');

  // Incident response
  await go('inc');
  for (const f of ['active', 'mitigated', 'resolved', 'all']) { await click(`#tgcIncFilter [data-filter="${f}"]`); }
  await evalq(() => document.querySelector('#tgcIncList [data-inc]').click());
  await h.wait(200);
  await h.shot('c-inc');
  for (const p of ['drain', 'rollback']) {
    const dis = await evalq((p) => document.querySelector(`#tgcIncDetail [data-play="${p}"]`).disabled, p);
    if (!dis) { await click(`#tgcIncDetail [data-play="${p}"]`); }
  }
  await click('#tgcPacketFmt [data-fmt="json"]');
  await waitFor(() => { try { return !!JSON.parse(document.getElementById('tgcPacket').textContent).incident; } catch (e) { return false; } }, 'packet JSON format');
  await click('[data-act="copy-report"]');
  await click('#tgcPacketFmt [data-fmt="md"]');
  await click('#tgcIncDetail [data-play="resolve"]');
  await waitFor(() => /resolved/i.test(document.querySelector('#tgcIncDetail .tg-pill:nth-child(2)').textContent), 'incident resolved');
  await waitFor(() => TG.consoleApp.isOpen() && document.querySelector('#tgcIncDetail [data-play="resolve"]').disabled, 'playbooks disabled after resolve');
  await h.shot('c-inc-resolved');
  await checkOverflow('inc');

  // Backend jobs (point the bridge at the mocked local API; the hosted default is "no backend")
  await page.evaluate(() => TG.api.setBase('http://localhost:8000'));
  await go('jobs');
  await click('#tgcPing');
  await waitFor(() => document.getElementById('tgcHealth').textContent === 'Healthy', 'ping health badge');
  const before = await evalq(() => TG.state.jobs.length);
  await click('#tgcDryRun');
  await waitFor((n) => TG.state.jobs.length === n + 1 && document.querySelectorAll('#tgcJobsTable tr').length === n + 1 &&
    +document.getElementById('tgcJobBadge').textContent === n + 1, 'dry-run job added to history table + badge', before);
  await click('[data-act="copy-curl"]');
  await evalq(() => document.querySelector('#tgcJobsTable [data-job]:not([aria-pressed="true"])').click());
  await h.wait(200);
  await h.shot('c-jobs');
  await checkOverflow('jobs');

  // Backend Bridge opens workModal via core delegation (stubbed modal part: element may be absent)
  // Drawer + Esc on mobile
  if (mobile) {
    await click('#tgcToggle');
    await h.wait(400);
    await h.shot('c-drawer');
    await page.keyboard.press('Escape');
    await h.wait(400);
    assert(await evalq(() => TG.consoleApp.isOpen() && !document.getElementById('tgSystemApp').classList.contains('tgc-drawer-open')), 'Esc closes drawer only');
  }

  // Scroll the overview to the bottom for a full-page look
  await go('overview');
  await evalq(() => { const m = document.getElementById('tgcMain'); m.scrollTop = m.scrollHeight; });
  await h.wait(400);
  await h.shot('c-overview-bottom');

  // Close via "Opening Reel"
  await click('[data-act="close"]');
  await h.wait(300);
  const closed = await evalq(() => ({ open: TG.consoleApp.isOpen(), html: document.documentElement.classList.contains('tg-console-open'), loop: TG.loop.active() }));
  assert(!closed.open && !closed.html && closed.loop, 'close state ' + JSON.stringify(closed));
  console.log(`[${width}] console steps passed`);
};
