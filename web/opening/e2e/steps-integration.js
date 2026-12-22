// Cross-part integration flows on the ASSEMBLED page: opening reel <-> modals <-> console.
// Run: node smoke.js --widths 1440,390 --fractions 0 --shots shots-integration --steps steps-integration.js
module.exports = async (page, h, width) => {
  const ev = (fn, ...a) => page.evaluate(fn, ...a);
  const ok = (m) => console.log(`[${width}]   ok  ${m}`);
  const assert = (c, m) => { if (!c) throw new Error('ASSERT: ' + m); ok(m); };
  const click = async (sel) => { await ev((s) => document.querySelector(s).click(), sel); await h.wait(250); };
  const loopActive = () => ev(() => TG.loop.active());

  // --- 0. baseline
  assert(await loopActive(), 'loop active at load');
  assert(await ev(() => TG.state.jobs.length === 1 && TG.state.jobs[0].mode === 'BOOT'), 'history starts with the BOOT job');
  assert(await ev(() => ['10-opening', '30-modals', '40-console'].length && !!TG.opening && !!TG.consoleApp), 'TG.opening and TG.consoleApp are registered');
  const dupIds = await ev(() => { const ids = [...document.querySelectorAll('[id]')].map((e) => e.id); return ids.filter((x, i) => ids.indexOf(x) !== i); });
  assert(dupIds.length === 0, 'no duplicate element ids: ' + dupIds.join(','));
  const modalIds = ['signinModal', 'loginModal', 'exploreModal', 'startModal', 'workModal', 'exportModal'];
  assert(await ev((ids) => ids.every((id) => { const m = document.getElementById(id); return m && m.classList.contains('tg-modal') && m.parentElement === document.getElementById(ids[0]).parentElement; }), modalIds), 'six modals are sibling elements');

  // --- 1. export modal suspends and resumes the render loop (before anything else could suspend it)
  await ev(() => TG.modal.open('exportModal')); await h.wait(500);
  assert(!(await loopActive()), 'export modal open -> loop suspended');
  await ev(() => TG.modal.close('exportModal')); await h.wait(500);
  assert(await loopActive(), 'export modal closed -> loop resumed');

  // --- 2. sign-in saves identity; console rail shows it; it persists across reload via localStorage
  await ev(() => TG.modal.open('signinModal')); await h.wait(300);
  await ev(() => { const i = document.getElementById('tgmSigninName'); i.value = 'Ada <b>Lovelace</b>'; });
  await ev(() => document.getElementById('tgmSigninForm').requestSubmit());
  await h.wait(500);
  const ident = await ev(() => ({ n: TG.state.nodeId, u: TG.state.userName }));
  assert(/^tg-node-[0-9a-f]{8}$/.test(ident.n || ''), 'collector id generated: ' + ident.n);
  assert((ident.u || '').includes('Ada'), 'user label saved');
  assert(await ev(() => document.getElementById('tgmSigninDone') && !document.getElementById('tgmSigninDone').hidden), 'sign-in success view is shown');

  // --- 3. sign-in success -> console (overview). Opening page hidden, scroll locked, loop suspended.
  await ev(() => document.querySelector('#signinModal [data-open-console]').click()); await h.wait(700);
  const c1 = await ev(() => ({
    open: TG.consoleApp.isOpen(),
    html: document.documentElement.classList.contains('tg-console-open'),
    hiddenReel: getComputedStyle(document.getElementById('tgOpening')).visibility,
    bodyOverflow: getComputedStyle(document.body).overflow,
    modalOpen: TG.modal.isOpen(),
    node: document.getElementById('tgcNodeId').textContent,
    user: document.getElementById('tgcUserLabel').textContent,
    userHtml: document.getElementById('tgcUserLabel').innerHTML,
  }));
  assert(c1.open && c1.html, 'sign-in -> console opens');
  assert(c1.hiddenReel === 'hidden' && c1.bodyOverflow === 'hidden', 'reel hidden and body scroll locked');
  assert(!c1.modalOpen, 'modals closed when the console opens');
  const t0 = Date.now();
  const railOk = await page.waitForFunction((n) => document.getElementById('tgcNodeId').textContent.includes(n), { timeout: 5000 }, ident.n)
    .then(() => true, () => false);
  const railMs = Date.now() - t0;
  assert(railOk, `console rail shows the synced node id (waited ${railMs} ms after the 700 ms settle; saw ${JSON.stringify(c1.node)})`);
  await page.waitForFunction(() => document.getElementById('tgcUserLabel').textContent.includes('Ada'), { timeout: 5000 }).catch(() => {});
  const userNow = await ev(() => ({ text: document.getElementById('tgcUserLabel').textContent, html: document.getElementById('tgcUserLabel').innerHTML }));
  assert(userNow.text.includes('Ada') && !/<b>/.test(userNow.html), 'console rail shows the user label, HTML-escaped: ' + JSON.stringify(userNow.text));
  assert(!(await loopActive()), 'console open -> opening loop suspended');
  await h.shot('console-open');

  // --- 4. console "Backend Bridge" opens the work modal ABOVE the console; run a dry-run via the modal
  await ev(() => document.querySelector('#tgSystemApp [data-open-modal="workModal"]').click()); await h.wait(500);
  const z = await ev(() => {
    const m = document.getElementById('workModal'); const p = m.querySelector('.tg-modal-panel').getBoundingClientRect();
    const top = document.elementFromPoint(p.left + p.width / 2, Math.min(p.top + 40, innerHeight - 5));
    return { zModal: +getComputedStyle(m).zIndex, zConsole: +getComputedStyle(document.getElementById('tgSystemApp')).zIndex, inside: !!(top && top.closest('#workModal')) };
  });
  assert(z.zModal > z.zConsole && z.inside, `work modal stacks above the console (z ${z.zModal} > ${z.zConsole})`);
  await ev(() => document.getElementById('tgmWorkPing').click()); await h.wait(3600);
  assert(await ev(() => !document.getElementById('tgmWorkFallback').hidden || TG.state.health === 'down' || TG.state.health === 'none'), 'ping with no backend -> fallback offered / health down or no-backend');
  const jobsBefore = await ev(() => TG.state.jobs.length);
  const badgeBefore = await ev(() => document.getElementById('tgcJobBadge').textContent.trim());
  await ev(() => document.getElementById('tgmWorkSim').click());
  await h.wait(2600);
  const jobsAfter = await ev(() => TG.state.jobs.length);
  assert(jobsAfter === jobsBefore + 1, `simulated run adds one job (${jobsBefore} -> ${jobsAfter})`);
  const last = await ev(() => TG.state.lastJob);
  assert(last && last.mode === 'SIMULATED' && /^job_/.test(last.id), 'job recorded as SIMULATED ' + (last && last.id));
  assert(await ev(() => document.getElementById('tgcJobBadge').textContent.trim()) !== badgeBefore, 'console jobs badge updated while the modal is open');
  await h.shot('work-modal-over-console');

  // --- 5. "View in Console" -> Backend Jobs view shows the new job
  await ev(() => document.querySelector('#workModal [data-open-console="jobs"]').click()); await h.wait(700);
  const jobsView = await ev((id) => ({ vis: !document.getElementById('tgcViewJobs').hidden, text: document.getElementById('tgcViewJobs').textContent }), last.id);
  assert(jobsView.vis && jobsView.text.includes(last.id) && jobsView.text.includes('job_boot0001'), 'Jobs view lists the new job and the boot job');
  await h.shot('jobs-view');

  // --- 6. Esc closes a modal, never the console; mobile drawer must not break this
  await ev(() => TG.modal.open('exploreModal')); await h.wait(300);
  await page.keyboard.press('Escape'); await h.wait(500);
  assert(!(await ev(() => TG.modal.isOpen())) && (await ev(() => TG.consoleApp.isOpen())), 'Esc closes the modal, console stays open');

  // --- 7. Opening Reel returns: reel visible, loop resumes, scroll position kept, finale bar updated
  await ev(() => window.scrollTo(0, 0));
  await ev(() => document.querySelector('#tgSystemApp [data-act="close"]').click()); await h.wait(800);
  const back = await ev(() => ({
    open: TG.consoleApp.isOpen(), html: document.documentElement.classList.contains('tg-console-open'),
    vis: getComputedStyle(document.getElementById('tgOpening')).visibility, active: TG.loop.active(),
    overflow: getComputedStyle(document.body).overflowY,
  }));
  assert(!back.open && !back.html && back.vis === 'visible' && back.active, 'Opening Reel: console closed, reel visible, loop resumed');
  assert(back.overflow !== 'hidden', 'body scroll unlocked');
  await h.scrollTo(1);
  const bar = await ev(() => document.getElementById('workStatusLabel').textContent);
  assert(/Work Completed/.test(bar) && bar.includes(last.id), 'finale bar shows "Work Completed • ' + last.id + '"');
  await h.shot('finale-after-work');

  // --- 8. reload: identity persisted; opening-page buttons open the right modals
  await page.reload({ waitUntil: 'networkidle0' }); await h.wait(1500);
  assert(await ev((n) => TG.state.nodeId === n, ident.n), 'node id persisted across reload');
  for (const [sel, id] of [['[data-open-modal="signinModal"]', 'signinModal'], ['[data-open-modal="loginModal"]', 'loginModal'], ['[data-open-modal="exploreModal"]', 'exploreModal'], ['[data-open-modal="startModal"]', 'startModal'], ['[data-open-modal="workModal"]', 'workModal'], ['[data-open-modal="exportModal"]', 'exportModal']]) {
    const exists = await ev((s) => !!document.querySelector('#tgOpening ' + s), sel);
    assert(exists, `opening page has an entry point for #${id}`);
  }
  // start launchpad -> console overview
  await ev(() => TG.modal.open('startModal')); await h.wait(300);
  await ev(() => document.querySelector('#startModal [data-open-console="overview"]').click()); await h.wait(600);
  assert(await ev(() => TG.consoleApp.isOpen()), 'start launchpad -> console');
  await ev(() => TG.consoleApp.close()); await h.wait(500);
  assert(await loopActive(), 'loop active again after closing the console');
};
