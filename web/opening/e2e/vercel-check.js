// Loads pages from the local Vercel emulation in headless Chrome and reports console errors,
// warnings, CSP violations, failed requests and requests to non-same-origin hosts.
// Usage: node vercel-check.js http://127.0.0.1:4173/ http://127.0.0.1:4173/opening/ ...
const puppeteer = require('puppeteer-core');
(async () => {
  const browser = await puppeteer.launch({ executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: 'new', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
  let bad = 0;
  for (const url of process.argv.slice(2)) {
    for (const width of [1440, 390]) {
      const page = await browser.newPage();
      await page.setViewport({ width, height: 900 });
      const issues = [];
      const origin = new URL(url).origin;
      const external = new Set();
      page.on('console', (m) => { if (['error', 'warning', 'warn'].includes(m.type())) issues.push(`console.${m.type()}: ${m.text()}`); });
      page.on('pageerror', (e) => issues.push(`pageerror: ${e.message}`));
      page.on('requestfailed', (r) => issues.push(`requestfailed: ${r.url()} ${r.failure() && r.failure().errorText}`));
      page.on('response', (r) => { if (r.status() >= 400) issues.push(`http ${r.status()}: ${r.url()}`); });
      page.on('request', (r) => { const o = new URL(r.url()).origin; if (o !== origin && !r.url().startsWith('data:') && !r.url().startsWith('blob:')) external.add(o); });
      await page.evaluateOnNewDocument(() => {
        window.__csp = [];
        document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(`${e.violatedDirective} blocked ${e.blockedURI || '(inline)'} ${e.sourceFile || ''}:${e.lineNumber || ''}`));
      });
      const resp = await page.goto(url, { waitUntil: 'networkidle0', timeout: 60000 }).catch((e) => { issues.push('goto: ' + e.message); return null; });
      await new Promise((r) => setTimeout(r, 2500));
      const csp = await page.evaluate(() => window.__csp).catch(() => []);
      const info = await page.evaluate(() => ({ title: document.title, overflow: document.documentElement.scrollWidth > window.innerWidth + 1, text: document.body.innerText.slice(0, 160).replace(/\s+/g, ' ') })).catch(() => ({}));
      const all = [...issues, ...csp.map((c) => 'csp: ' + c)];
      if (info.overflow) all.push('horizontal overflow');
      bad += all.length;
      console.log(`\n== ${url} @${width}px status=${resp && resp.status()} title="${info.title}"`);
      console.log(`   text: ${info.text}`);
      console.log(`   external origins: ${[...external].join(', ') || 'none'}`);
      for (const i of all) console.log('   ! ' + i);
      if (!all.length) console.log('   ok: no console errors/warnings, CSP violations, failed requests or overflow');
      await page.close().catch(() => {});
    }
  }
  await browser.close();
  console.log(`\nTOTAL ISSUES: ${bad}`);
  process.exit(bad ? 1 : 0);
})();
