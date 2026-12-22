// Click-through checks for the opening part (run via smoke.js --steps steps-opening.js).
module.exports = async (page, h, w) => {
  const ev = (fn, ...a) => page.evaluate(fn, ...a);
  const ok = (c, m) => { if (!c) throw new Error('ASSERT failed: ' + m); console.log(`[${w}]   ok  ${m}`); };
  const P = () => ev(() => window.scrollY / (document.documentElement.scrollHeight - innerHeight));
  const txt = (sel) => ev((s) => document.querySelector(s).textContent.trim(), sel);
  const playing = () => ev(() => document.getElementById('tgOpening').classList.contains('is-playing'));
  const near = (a, b, tol) => Math.abs(a - b) <= tol;
  // Focus first: the opening brings a focused control into view, as for keyboard users.
  const clickInView = async (sel) => { await page.focus(sel); await h.wait(1600); await page.click(sel); };

  ok(await ev(() => !!(window.TG && TG.opening && TG.opening.jumpToBox && TG.opening.replay)), 'TG.opening API registered');
  ok(await ev(() => !!document.querySelector('#tgOpening #filmStrip')), '#filmStrip inside #tgOpening');

  // Key frames per scene
  for (const p of [0.02, 0.19, 0.35, 0.5, 0.6, 0.7, 0.79, 0.88, 0.95]) {
    await ev((p) => TG.opening.jumpToProgress(p), p);
    await h.wait(1600);
    await h.shot('p' + String(p).replace('.', '_'));
  }
  ok(await ev(() => document.getElementById('tgoHeader').classList.contains('is-dark')), 'header inverts in Scene 04');
  ok(/04 Start/i.test(await txt('#tgoChapter')), 'chapter label 04 Start');

  // Header jump buttons
  await page.click('#tgoHeader [data-tgo-jump="start"]');
  await h.wait(1500);
  ok((await P()) > 0.8, 'header Start jumps to Scene 04');
  await page.click('#tgoTop');
  await h.wait(1500);
  ok((await P()) < 0.01, 'back-to-top returns to p=0');
  ok(!(await ev(() => document.getElementById('tgoHeader').classList.contains('is-dark'))), 'header light again in Scene 00');
  if (w >= 768) {
    await page.click('#tgoHeader [data-tgo-jump="flow"]');
    await h.wait(1500);
    ok(near(await P(), 0.19, 0.01), 'Explore the flow jumps to Scene 01');
    ok(/01 Domains/i.test(await txt('#tgoChapter')), 'chapter label 01 Domains');
    await ev(() => TG.opening.jumpToProgress(0));
    await h.wait(1200);
  }

  // Reel playback, pause, speed
  await page.click('#tgoTransport [data-tgo-play]');
  await h.wait(1200);
  const t1 = await txt('#tgoTime');
  ok(await playing(), 'transport Play starts the reel');
  await h.wait(1200);
  const t2 = await txt('#tgoTime');
  ok(t2 > t1, `timecode advances (${t1} -> ${t2})`);
  ok(/Pause Reel/.test(await txt('#tgoHeader [data-tgo-playlabel]')), 'header shows Pause Reel while playing');
  await h.shot('reel-playing');
  await page.click('#tgoHeader [data-tgo-play]');
  ok(!(await playing()), 'header button pauses the reel');
  await page.click('#tgoSpeed');
  ok((await txt('#tgoSpeed')) === '1.5x', 'speed 1.5x');
  await page.click('#tgoSpeed');
  ok((await txt('#tgoSpeed')) === '0.75x', 'speed 0.75x');
  await page.click('#tgoSpeed');
  ok((await txt('#tgoSpeed')) === '1x', 'speed back to 1x');
  await page.click('#tgoTransport [data-tgo-play]');
  await h.wait(400);
  await page.mouse.move(w / 2, 300);
  await page.mouse.wheel({ deltaY: 80 });
  await h.wait(500);
  ok(!(await playing()), 'wheel input pauses the reel');

  // Timeline scrub: click, drag, keyboard
  const tb = await (await page.$('#tgoTimeline')).boundingBox();
  await page.mouse.click(tb.x + tb.width * 0.5, tb.y + tb.height / 2);
  await h.wait(1500);
  ok(near(await P(), 0.5, 0.02), 'timeline click seeks to ~50%');
  ok(/03 Box/i.test(await txt('#tgoChapter')), 'chapter label shows 03 Box n/4');
  await page.mouse.move(tb.x + tb.width * 0.2, tb.y + tb.height / 2);
  await page.mouse.down();
  for (let i = 1; i <= 6; i++) { await page.mouse.move(tb.x + tb.width * (0.2 + i * 0.1), tb.y + tb.height / 2); await h.wait(30); }
  await page.mouse.up();
  await h.wait(1500);
  ok(near(await P(), 0.8, 0.02), 'timeline drag scrubs to ~80%');
  await page.focus('#tgoTimeline');
  await page.keyboard.press('Home');
  await h.wait(300);
  ok((await P()) < 0.005, 'timeline Home key -> start');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('ArrowRight');
  await h.wait(300);
  ok(near(await P(), 0.02, 0.005), 'timeline arrows step 1%');
  await page.keyboard.press('End');
  await h.wait(1500);
  ok((await P()) > 0.995, 'timeline End key -> end');
  ok(await ev(() => document.getElementById('tgoTimeline').getAttribute('aria-valuenow') === '100'), 'aria-valuenow tracks progress');

  // Scene 03 boxes
  await ev(() => TG.opening.jumpToBox(2));
  await h.wait(1600);
  ok((await txt('#tgoBoxCount')) === 'Box 03 / 04', 'jumpToBox(2) -> counter Box 03 / 04');
  ok((await txt('#tgoSpecTitle')) === (await ev(() => TG.domains[2].name)), 'spec card synced to box 03');
  ok(await ev(() => document.querySelector('[data-tgo-box="2"][aria-expanded]').getAttribute('aria-expanded') === 'true'), 'box 03 expanded');
  await h.shot('box3');
  await page.click('#tgoBoxes [data-tgo-box="2"]');
  await h.wait(700);
  ok(await ev(() => document.querySelector('#tgoBoxes [data-tgo-box="2"]').getAttribute('aria-expanded') === 'false'), 'clicking the open box closes it');
  await page.click('#tgoBoxes [data-tgo-box="2"]');
  await h.wait(700);
  ok(await ev(() => document.querySelector('#tgoBoxes [data-tgo-box="2"]').getAttribute('aria-expanded') === 'true'), 'clicking again reopens it');
  await page.click('#tgoBoxes [data-tgo-box="0"]');
  await h.wait(1600);
  ok((await txt('#tgoBoxCount')) === 'Box 01 / 04', 'clicking box 01 scrolls to its frame');
  await page.click('#tgoOpenAll');
  await h.wait(1200);
  ok((await txt('#tgoOpenAll')) === 'Resume Scroll', 'Open All -> Resume Scroll label');
  ok(await ev(() => [...document.querySelectorAll('#tgoBoxes [aria-expanded]')].every((b) => b.getAttribute('aria-expanded') === 'true')), 'Open All expands every box');
  await h.shot('open-all');
  await page.click('#tgoOpenAll');
  await h.wait(1000);
  ok((await txt('#tgoOpenAll')) === 'Open All', 'Resume Scroll returns to scroll-driven boxes');
  ok(await ev(() => document.getElementById('tgoSpecOpen').getAttribute('data-open-modal') === 'exploreModal'), 'Open Spec targets #exploreModal');

  // Footer box links + replay
  await ev(() => TG.opening.jumpToProgress(1));
  await h.wait(1500);
  await clickInView('footer [data-tgo-box="1"]');
  await h.wait(1700);
  ok((await txt('#tgoBoxCount')) === 'Box 02 / 04', 'footer link jumps to box 02');

  // Finale wiring
  const wiring = await ev(() => ({
    start: !!document.querySelector('#tgoScene04 [data-open-modal="startModal"]'),
    dl: !!document.querySelector('#tgoScene04 [data-open-modal="exportModal"]'),
    signin: !!document.querySelector('.tgo-gate[data-open-modal="signinModal"]'),
    login: !!document.querySelector('.tgo-gate[data-open-modal="loginModal"]'),
    explore: !!document.querySelector('.tgo-gate[data-open-modal="exploreModal"]'),
    work: !!document.querySelector('.tgo-work [data-open-modal="workModal"]'),
    api: !!document.querySelector('footer [data-open-console="jobs"]'),
    impact: [...document.querySelectorAll('.tgo-impact')].map((e) => e.textContent).join('|')
  }));
  ok(wiring.start && wiring.dl && wiring.signin && wiring.login && wiring.explore && wiring.work && wiring.api, 'finale buttons wired to modals/console');
  ok(wiring.impact === '0.569|60 s|51|67%', 'impact strip uses the measured numbers only');

  // cURL preview sync + copy
  ok(/curl -X POST '(https:\/\/<your-api>|http:\/\/localhost:8000)\/v1\/work\/start'/.test(await txt('#workCurlPreview')), 'cURL preview uses the API base + proposed work path');
  await ev(() => { TG.api.setBase('http://example.test:9000'); TG.setState({ token: 'secret' }); });
  const curl = await txt('#workCurlPreview');
  ok(/example\.test:9000/.test(curl) && /Bearer \*\*\*\*/.test(curl) && !/secret/.test(curl), 'cURL preview re-syncs on state:changed (token masked)');
  await ev(() => { TG.api.setBase(''); TG.setState({ token: '' }); });
  await ev(() => TG.opening.jumpToProgress(1));
  await h.wait(1500);
  await clickInView('#tgoCopyCurl');
  await h.wait(300);
  ok(/cURL request copied|Copy failed/.test(await ev(() => document.getElementById('tgToast').textContent)), 'Copy shows a toast');

  // Hosted with no API configured: ping sends nothing and the bar says so
  if (await ev(() => !TG.api.configured())) {
    await clickInView('#tgoPing');
    await h.wait(400);
    ok(/No backend configured/.test(await txt('#workStatusLabel')), 'no API configured -> "No backend" status, nothing sent');
  }
  // Health ping against a base URL (intercepted) + status label
  await ev(() => TG.api.setBase('http://localhost:8000'));
  await page.setRequestInterception(true);
  const handler = (r) => {
    if (r.url() === 'http://localhost:8000/healthz') {
      r.respond({ status: 200, contentType: 'application/json', headers: { 'Access-Control-Allow-Origin': '*' }, body: '{"status":"ok"}' });
    } else { r.continue(); }
  };
  page.on('request', handler);
  await clickInView('#tgoPing');
  await h.wait(800);
  page.off('request', handler);
  await page.setRequestInterception(false);
  ok(/Backend online/.test(await txt('#workStatusLabel')), 'ping -> health up -> status label');
  ok(/All Systems Operational/.test(await txt('#tgoStatusPill')), 'footer pill reflects health');
  await ev(() => TG.api.setBase(''));
  await ev(() => TG.bus.emit('work:completed', { id: 'job_test1234', mode: 'SIMULATED' }));
  ok((await txt('#workStatusLabel')) === 'Work Completed • job_test1234', 'work:completed updates the bar');
  await h.shot('finale-completed');

  // Loop gate: suspended -> no film updates and no reel; resumed -> updates again
  const ft = () => ev(() => document.getElementById('filmStrip').style.transform);
  await ev(() => TG.loop.suspend('console'));
  const before = await ft();
  await ev(() => { TG.opening.playReel(); TG.opening.jumpToProgress(0.3); });
  await h.wait(600);
  ok((await ft()) === before && !(await playing()), 'suspended loop: no rendering, reel refuses to play');
  await ev(() => TG.loop.resume('console'));
  await h.wait(1500);
  ok((await ft()) !== before, 'loop:resume restarts rendering');

  // Watch Again (replay) from the footer
  await ev(() => TG.opening.jumpToProgress(1));
  await h.wait(1500);
  await clickInView('footer [data-tgo-replay]');
  await h.wait(600);
  ok((await playing()) && (await P()) < 0.1, 'Watch Again replays from the start');
  await ev(() => TG.opening.pauseReel());

  const ov = await h.overflow();
  ok(ov.scrollWidth <= ov.clientWidth, `no horizontal overflow after interactions (${ov.scrollWidth}/${ov.clientWidth})`);

  // Fallback: no WebGL -> CSS glass, still no errors
  const browser = page.browser();
  const extra = async (name, prep) => {
    const p2 = await browser.newPage();
    await p2.setViewport({ width: w, height: w < 700 ? 844 : 900, deviceScaleFactor: 1 });
    p2.on('console', (m) => { if (m.type() === 'error') h.errors.push(`[${name}] console.error: ` + m.text()); });
    p2.on('pageerror', (e) => h.errors.push(`[${name}] pageerror: ` + e.message));
    await prep(p2);
    await p2.goto(page.url(), { waitUntil: 'networkidle0', timeout: 60000 });
    await new Promise((r) => setTimeout(r, 1500));
    return p2;
  };
  const fb = await extra('nowebgl', (p2) => p2.evaluateOnNewDocument(() => {
    const orig = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (type, ...a) { return /webgl/i.test(type) ? null : orig.call(this, type, ...a); };
  }));
  ok(await fb.evaluate(() => document.getElementById('tgoGlass').classList.contains('is-on') && getComputedStyle(document.getElementById('tgoGL')).display === 'none'), 'no WebGL -> CSS glass fallback');
  await fb.screenshot({ path: require('path').join(process.argv[process.argv.indexOf('--shots') + 1], `${w}-fallback.png`) });
  await fb.close();

  const rm = await extra('reduced', (p2) => p2.emulateMediaFeatures([{ name: 'prefers-reduced-motion', value: 'reduce' }]));
  ok(await rm.evaluate(() => [...document.querySelectorAll('#tgoHeroTitle [data-rv]')].every((e) => e.style.opacity === '1')), 'reduced motion: hero visible without intro');
  ok(await rm.evaluate(() => !document.getElementById('tgOpening').classList.contains('is-playing')), 'reduced motion: no autoplay');
  await rm.close();
};
