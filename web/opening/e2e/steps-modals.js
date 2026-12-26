// Click-through for the six modals (30-modals.html + 35-modals.js). Used by smoke.js --steps.
const fs = require('fs');
const path = require('path');

module.exports = async (page, h, width) => {
  const ev = (fn, ...a) => page.evaluate(fn, ...a);
  const assert = (cond, msg) => { if (!cond) throw new Error('ASSERT: ' + msg); };
  const log = (...a) => console.log(`[${width}]`, ...a);
  const open = async (id) => { await ev((i) => TG.modal.open(i), id); await h.wait(450); };
  const close = async (id) => { await ev((i) => TG.modal.close(i), id); await h.wait(400); };
  const noOverflow = async (tag) => {
    const o = await h.overflow();
    const inner = await ev(() => [...document.querySelectorAll('.tg-modal.is-open .tgm-body')]
      .map((b) => ({ sw: b.scrollWidth, cw: b.clientWidth })));
    const bad = o.scrollWidth > o.clientWidth || inner.some((i) => i.sw > i.cw + 1);
    if (bad) throw new Error(`overflow in ${tag}: ${JSON.stringify({ o, inner })}`);
  };
  // Scroll the target to the middle of its scroller first, so bottom-right toasts never cover it.
  const click = async (sel) => { await ev((x) => document.querySelector(x).scrollIntoView({ block: 'center' }), sel); await h.wait(60); await page.click(sel); };
  const visible = (sel) => ev((s) => { const el = document.querySelector(s); return !!el && !el.closest('[hidden]') && el.getClientRects().length > 0; }, sel);
  const waitFor = async (fn, ms, what) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { if (await ev(fn)) return; await h.wait(100); }
    throw new Error('timeout waiting for ' + what);
  };

  // ------------------------------------------------ sign in
  await open('signinModal');
  assert(await ev(() => document.activeElement.id === 'tgmSigninName'), 'sign-in focuses the name field');
  await h.shot('signin-form');
  await ev(() => { document.getElementById('tgmSigninName').value = ''; });   // localStorage may prefill it
  await click('#tgmSigninForm button[type=submit]');
  assert(await ev(() => document.getElementById('tgmSigninErr').textContent.length > 0), 'empty label rejected');
  await page.type('#tgmSigninName', '  Payments <b>SRE</b>  ');
  await click('#tgmSigninForm button[type=submit]');
  await h.wait(250);
  const s1 = await ev(() => ({ node: TG.state.nodeId, user: TG.state.userName, shown: document.getElementById('tgmSigninId').textContent,
    stored: localStorage.getItem('traceguard.nodeId'), who: document.getElementById('tgmSigninWho').innerHTML }));
  assert(/^tg-node-[0-9a-f]{8}$/.test(s1.node) && s1.shown === s1.node && JSON.parse(s1.stored) === s1.node, 'node id generated + stored');
  assert(s1.user === 'Payments <b>SRE</b>' && s1.who.includes('&lt;b&gt;'), 'label saved and rendered as text');
  await click('#tgmSigninCopy');
  await noOverflow('signin');
  await h.shot('signin-done');
  await click('#tgmSigninDone [data-open-console]');
  await h.wait(400);
  assert(!(await ev(() => TG.modal.isOpen('signinModal'))), 'launch console closes the modal');
  log('signin ok', s1.node);

  // ------------------------------------------------ login
  await open('loginModal');
  await ev(() => { document.getElementById('tgmLoginUser').value = ''; });
  await page.type('#tgmLoginUser', 'On-call SRE');
  await page.keyboard.press('Enter');
  await h.wait(200);
  assert(await visible('#tgmLoginStep2'), 'MFA step shown');
  const code = await ev(() => document.getElementById('tgmLoginCodeShow').textContent.replace(/\s/g, ''));
  assert(/^\d{6}$/.test(code), 'six-digit code');
  const wrong = code === '000000' ? '111111' : '000000';
  await page.type('#tgmLoginCode', wrong);
  await page.keyboard.press('Enter');
  assert(await ev(() => document.getElementById('tgmLoginCodeErr').textContent.includes('does not match')), 'wrong code rejected');
  await h.shot('login-mfa');
  await ev(() => { document.getElementById('tgmLoginCode').value = ''; });
  await page.type('#tgmLoginCode', 'ab' + code);   // non-digits are stripped
  await page.keyboard.press('Enter');
  await h.wait(250);
  assert(await visible('#tgmLoginStep3'), 'session step shown');
  assert(await ev(() => TG.state.userName === 'On-call SRE'), 'login saves user label');
  assert(await ev(() => document.querySelector('#tgmLoginStep3 .tgm-ok').textContent.includes('TLS 1.3 / MFA verified (simulated session)')), 'honest label');
  await noOverflow('login');
  await h.shot('login-done');
  await close('loginModal');
  log('login ok');

  // ------------------------------------------------ explore
  await open('exploreModal');
  assert(await ev(() => document.activeElement.id === 'tgmExTab0'), 'first tab focused');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  assert(await ev(() => document.getElementById('tgmExTab2').getAttribute('aria-selected') === 'true' && document.activeElement.id === 'tgmExTab2'), 'arrow keys move tabs');
  assert(await ev(() => document.getElementById('tgmExCode').textContent.includes('otlp_spans')), 'dist payload shown');
  await page.keyboard.press('End');
  assert(await ev(() => document.getElementById('tgmExTab3').getAttribute('aria-selected') === 'true'), 'End selects last tab');
  await page.keyboard.press('ArrowRight');
  assert(await ev(() => document.getElementById('tgmExTab0').getAttribute('aria-selected') === 'true'), 'wraps to first');
  await click('#tgmExTab1');
  assert(await ev(() => document.querySelectorAll('#tgmExCode .tgm-jk').length > 3 && document.getElementById('tgmExConsole').getAttribute('data-open-console') === 'pred'), 'highlighted pred payload');
  await click('#tgmExCopy');
  await noOverflow('explore');
  await h.shot('explore');
  await close('exploreModal');
  log('explore ok');

  // ------------------------------------------------ start launchpad -> work
  await open('startModal');
  await noOverflow('start');
  await h.shot('start');
  await ev(() => TG.api.setBase(''));   // isolate from a base saved by an earlier run on this origin
  await click('[data-tgm-goto="workModal"]');
  await h.wait(500);
  assert(await ev(() => !TG.modal.isOpen('startModal') && TG.modal.isOpen('workModal')), 'launchpad hands over to work modal');

  // ------------------------------------------------ work modal
  await ev(() => { window.__done = []; TG.bus.on('work:completed', (j) => window.__done.push(j)); });
  // Default base: config.json apiBaseUrl when the deployment has one ('' = no API), else
  // http://localhost:8000 on a local page (file:// or localhost without config.json), else ''.
  const url = await ev(() => document.getElementById('tgmWorkUrl').value);
  const defaultBase = await ev(() => {
    const local = location.protocol === 'file:' || /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
    return TG.api.configBase !== null ? TG.api.configBase : (local ? 'http://localhost:8000' : '');
  });
  assert(url === defaultBase, 'default API base shown: ' + JSON.stringify(url));
  if (defaultBase === '') {
    // no backend: Ping sends nothing and says so
    await click('#tgmWorkPing');
    await waitFor(() => document.getElementById('tgmWorkHealth').textContent.includes('no backend'), 3000, 'no-backend ping');
  }
  // point the bridge at the (absent) local API so the live-failure path is exercised below
  await ev(() => { const i = document.getElementById('tgmWorkUrl'); i.value = 'http://localhost:8000'; i.dispatchEvent(new Event('change')); });
  assert(await ev(() => TG.api.url() === 'http://localhost:8000/v1/work/start' && TG.api.healthUrl() === 'http://localhost:8000/healthz'), 'base URL -> proposed work path and real /healthz');
  await page.type('#tgmWorkToken', 's3cret-token');
  await h.wait(100);
  const curl = await ev(() => document.getElementById('tgmWorkCurl').textContent);
  assert(curl.includes('Bearer ****') && !curl.includes('s3cret'), 'token masked in cURL');
  assert(await ev(() => !localStorage.getItem('traceguard.token')), 'token not persisted');
  // invalid URL -> message, nothing saved
  await ev(() => { const i = document.getElementById('tgmWorkUrl'); i.value = 'not a url'; i.dispatchEvent(new Event('change')); });
  assert(await ev(() => document.getElementById('tgmWorkUrlMsg').getAttribute('data-kind') === 'err' && TG.api.url().startsWith('http://localhost:8000')), 'invalid URL rejected');
  await click('#tgmWorkUrlReset');
  await ev(() => { const i = document.getElementById('tgmWorkUrl'); i.value = 'http://localhost:8000'; i.dispatchEvent(new Event('change')); });
  // cluster
  await ev(() => { const i = document.getElementById('tgmWorkCluster'); i.value = 'kind-boutique'; i.dispatchEvent(new Event('change')); });
  assert(await ev(() => TG.state.clusterId === 'kind-boutique' && document.getElementById('tgmWorkCurl').textContent.includes('kind-boutique')), 'cluster saved + preview synced');
  // uncheck one domain
  await click('#tgmWorkDomains label:nth-child(3)');
  assert(await ev(() => !document.getElementById('tgmWorkCurl').textContent.includes('"dist"')), 'domain toggle updates preview');
  await click('#tgmWorkFetch');
  // ping (no backend: fails)
  await click('#tgmWorkPing');
  await waitFor(() => document.getElementById('tgmWorkHealth').textContent.includes('down'), 6000, 'ping result');
  const jobsBefore = await ev(() => TG.state.jobs.length);
  await click('#tgmWorkStart');
  await waitFor(() => !document.getElementById('tgmWorkFallback').hidden, 10000, 'fallback banner');
  const failed = await ev(() => TG.state.jobs[0]);
  assert(failed.mode === 'LIVE' && failed.status === 'failed', 'failed live attempt recorded');
  assert(await ev(() => window.__done.length === 0), 'no work:completed on failure');
  await noOverflow('work-failed');
  await h.shot('work-fallback');
  await click('#tgmWorkSim');
  assert(await ev(() => document.getElementById('tgmWorkSim').disabled && document.getElementById('tgmWorkStart').disabled), 'double submit blocked while running');
  await click('#tgmWorkStart');   // ignored while running
  await waitFor(() => window.__done.length === 1, 5000, 'simulated job');
  const job = await ev(() => window.__done[0]);
  assert(job.mode === 'SIMULATED' && job.status === 'completed' && /^job_/.test(job.id) && job.domains.length === 3, 'simulated job shape');
  assert(await ev(() => TG.state.jobs.length) === jobsBefore + 2, 'exactly one failed + one simulated job added');
  assert(await ev(() => document.getElementById('tgmWorkFallback').hidden), 'banner hidden after success');
  await h.wait(300);
  await noOverflow('work-done');
  await h.shot('work-simulated');
  await ev(() => { document.getElementById('tgmWorkResp').scrollIntoView({ block: 'center' }); });
  await h.wait(200);
  await h.shot('work-simulated-resp');
  await click('#workModal [data-open-console="jobs"]');
  await h.wait(400);
  assert(!(await ev(() => TG.modal.isOpen('workModal'))), 'view in console closes modal');
  log('work ok', job.id);

  // ------------------------------------------------ export studio
  await open('exportModal');
  assert(!(await ev(() => TG.loop.active())), 'loop suspended while export is open');
  const fmt = await ev(() => document.getElementById('tgmExpFormat').textContent);
  log('export format:', fmt);
  for (const t of [0.4, 1.6, 3.6, 5.9, 7.2, 8.6, 10.5, 12.4, 14]) {
    await ev((v) => { const s = document.getElementById('tgmExpScrub'); s.value = v; s.dispatchEvent(new Event('input')); }, t);
    await h.wait(450);
    if (width >= 700) {
      // full-resolution frame grab from the canvas itself
      const data = await ev(() => document.getElementById('tgmExpCanvas').toDataURL('image/png'));
      const dir = path.dirname(path.resolve(process.argv[process.argv.indexOf('--shots') + 1] || '.', 'x'));
      fs.writeFileSync(path.join(dir, `canvas-${String(t).replace('.', '_')}.png`), Buffer.from(data.split(',')[1], 'base64'));
    }
  }
  await h.shot('export-end');
  assert(await ev(() => document.getElementById('tgmExpChapter').textContent === '04 Start'), 'chapter label');
  await click('#tgmExpPlay');
  await h.wait(600);
  await click('#tgmExpPlay');
  await click('#tgmExpRes [data-res="1080"]');
  await h.wait(300);
  assert(await ev(() => document.getElementById('tgmExpSize').textContent.startsWith('1920')), '1080p toggle');
  await noOverflow('export');
  await h.shot('export-1080');
  // short recording, then cancel
  await click('#tgmExpRecord');
  await h.wait(1500);
  const mid = await ev(() => ({ pct: document.getElementById('tgmExpPct').textContent, w: document.getElementById('tgmExpCanvas').width, msg: document.getElementById('tgmExpMsg').textContent }));
  log('recording mid:', JSON.stringify(mid));
  await h.shot('export-recording');
  await click('#tgmExpCancel');
  await h.wait(600);
  const after = await ev(() => document.getElementById('tgmExpMsg').textContent);
  assert(/cancelled/.test(after), 'cancel message: ' + after);
  if (width >= 700) {
    // one full 14 s recording at 720p, downloaded to the shots folder
    const shots = path.resolve(process.argv[process.argv.indexOf('--shots') + 1]);
    const cdp = await page.createCDPSession();
    await cdp.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: shots });
    await click('#tgmExpRes [data-res="720"]');
    await click('#tgmExpRecord');
    await waitFor(() => !document.getElementById('tgmExpLink').hidden || document.getElementById('tgmExpMsg').getAttribute('data-kind') === 'err', 25000, 'recording end');
    const end = await ev(() => ({ msg: document.getElementById('tgmExpMsg').textContent, link: document.getElementById('tgmExpLink').textContent }));
    log('recording end:', JSON.stringify(end));
    await h.wait(1500);
    const files = fs.readdirSync(shots).filter((f) => f.startsWith('traceguard-reel'));
    files.forEach((f) => log('downloaded', f, fs.statSync(path.join(shots, f)).size, 'bytes'));
    assert(files.length > 0, 'video file downloaded');
    await h.shot('export-done');
  }
  await close('exportModal');
  // In the assembled page the earlier "View in Console" step left the console open, which
  // legitimately keeps the opening loop suspended; close it so only the export reason is tested.
  await ev(() => { if (TG.consoleApp && TG.consoleApp.isOpen()) { TG.consoleApp.close(); } });
  await h.wait(400);
  assert(await ev(() => TG.loop.active()), 'loop resumed after export closes');

  // Esc closes the top modal
  await open('startModal');
  await page.keyboard.press('Escape');
  await h.wait(400);
  assert(!(await ev(() => TG.modal.isOpen())), 'Esc closes');
  log('export ok');

  // The backend is intentionally absent: drop the expected connection-refused noise from the error list.
  const expected = /localhost:8000|ERR_CONNECTION_REFUSED/;
  const before = h.errors.length;
  for (let i = h.errors.length - 1; i >= 0; i--) { if (expected.test(h.errors[i])) h.errors.splice(i, 1); }
  log(`filtered ${before - h.errors.length} expected backend-unreachable entries`);
};
