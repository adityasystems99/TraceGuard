module.exports = async (page, h, width) => {
  const ev = (fn, ...a) => page.evaluate(fn, ...a);
  const P = '<img src=x onerror="window.__xss=(window.__xss||0)+1"><script>window.__xss=99</script>"\'`';
  await ev((P) => {
    TG.setState({ nodeId: P, userName: P, clusterId: P });
    TG.jobs.add({ id: P, mode: 'LIVE', status: 'completed', http: 200, domains: ['obs'], cluster: P, startedAt: Date.now(), durationMs: 5, endpoint: P,
      response: { job_id: P, message: P } });
    TG.bus.emit('work:completed', TG.state.lastJob);
    TG.toast(P, 'warn');
  }, P);
  await h.wait(500);
  for (const v of ['overview', 'obs', 'pred', 'dist', 'inc', 'jobs']) {
    await ev((v) => TG.openConsole(v), v); await h.wait(700);
  }
  for (const id of ['signinModal', 'loginModal', 'exploreModal', 'startModal', 'workModal']) {
    await ev((id) => TG.modal.open(id), id); await h.wait(300); await ev((id) => TG.modal.close(id), id);
  }
  await ev(() => TG.consoleApp.close()); await h.wait(400);
  await h.scrollTo(1);
  const r = await ev(() => ({
    fired: window.__xss || 0,
    injectedImgs: document.querySelectorAll('img[src="x"]').length,
    injectedScripts: [...document.querySelectorAll('script')].filter(s => s.textContent.includes('__xss=99')).length,
    sawPayloadText: document.body.textContent.includes('onerror'),
  }));
  console.log(`[${width}] xss result: ${JSON.stringify(r)}`);
  if (r.fired || r.injectedImgs || r.injectedScripts) throw new Error('HTML injection succeeded: ' + JSON.stringify(r));
  console.log(`[${width}]   ok  hostile strings are escaped everywhere (payload shown as text: ${r.sawPayloadText})`);
};
