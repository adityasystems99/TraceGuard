// Smoke harness for opening/traceguard_opening.html (headless Chrome via puppeteer-core).
//   node smoke.js [--file HTML] [--shots DIR] [--widths 1440,390] [--fractions 0,0.2,...] [--steps steps.js]
// Prints console errors, page errors, failed requests and horizontal overflow; exits 1 on any error.
// --steps: a JS module exporting async (page, helpers) => {} for extra interactions.
const path = require('path');
const fs = require('fs');
const puppeteer = require('puppeteer-core');
const args = process.argv.slice(2);
const opt = (k, d) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const FILE = path.resolve(opt('--file', path.join(__dirname, '../../../opening/traceguard_opening.html')));
const SHOTS = opt('--shots', null);
const WIDTHS = opt('--widths', '1440,390').split(',').map(Number);
const FRACTIONS = opt('--fractions', '0,0.12,0.27,0.42,0.55,0.66,0.78,0.9,1').split(',').map(Number);
const STEPS = opt('--steps', null);
const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
(async () => {
  if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
  const browser = await puppeteer.launch({ executablePath: CHROME, headless: 'new',
    args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--no-first-run'] });
  let problems = 0;
  for (const w of WIDTHS) {
    const page = await browser.newPage();
    const h = w < 700 ? 844 : 900;
    await page.setViewport({ width: w, height: h, deviceScaleFactor: 1 });
    const errors = [];
    page.on('console', m => { if (m.type() === 'error') errors.push('console.error: ' + m.text()); });
    page.on('pageerror', e => errors.push('pageerror: ' + (e && e.message)));
    page.on('requestfailed', r => errors.push('requestfailed: ' + r.url() + ' ' + (r.failure() && r.failure().errorText)));
    await page.goto(opt('--url', null) || ('file:///' + FILE.replace(/\\/g, '/')), { waitUntil: 'networkidle0', timeout: 60000 });
    await page.evaluate(() => document.fonts && document.fonts.ready);
    await new Promise(r => setTimeout(r, 1200));
    const helpers = {
      shot: async (name) => { if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `${w}-${name}.png`) }); },
      wait: (ms) => new Promise(r => setTimeout(r, ms)),
      scrollTo: async (f) => {
        await page.evaluate((f) => {
          const max = document.documentElement.scrollHeight - innerHeight;
          window.scrollTo(0, Math.round(max * f));
        }, f);
        await new Promise(r => setTimeout(r, 1400));
      },
      overflow: () => page.evaluate(() => {
        const de = document.documentElement;
        const wide = [...document.querySelectorAll('body *')].filter(el => {
          const r = el.getBoundingClientRect(); return r.width > 0 && r.right > de.clientWidth + 1 &&
            getComputedStyle(el).position !== 'fixed' && !el.closest('.tg-modal:not(.is-open)') && !el.closest('#tgSystemApp.hidden');
        }).slice(0, 5).map(el => (el.id ? '#' + el.id : el.tagName.toLowerCase() + '.' + String(el.className).slice(0, 60)));
        return { scrollWidth: de.scrollWidth, clientWidth: de.clientWidth, wide };
      }),
      errors,
    };
    for (const f of FRACTIONS) {
      await helpers.scrollTo(f);
      await helpers.shot('scroll-' + String(f).replace('.', '_'));
    }
    const ov = await helpers.overflow();
    if (ov.scrollWidth > ov.clientWidth) { problems++; console.log(`[${w}] HORIZONTAL OVERFLOW`, JSON.stringify(ov)); }
    if (STEPS) {
      try { await require(path.resolve(STEPS))(page, helpers, w); }
      catch (e) { problems++; console.log(`[${w}] STEPS FAILED: ${e && e.stack || e}`); }
    }
    // Steps that ping or start the backend with none running expect exactly this failed request.
    const offline = (e) => args.includes('--expect-offline') && /localhost:8000|ERR_CONNECTION_REFUSED/.test(e);
    const uniq = [...new Set(errors)].filter((e) => !offline(e));
    uniq.forEach(e => console.log(`[${w}] ${e}`));
    problems += uniq.length;
    console.log(`[${w}] done: ${uniq.length} error(s), overflow=${ov.scrollWidth > ov.clientWidth}`);
    await page.close();
  }
  await browser.close();
  process.exit(problems ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
