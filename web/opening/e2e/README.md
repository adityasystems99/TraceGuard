# Opening reel: browser checks

Headless-Chrome checks for the opening reel and for the Vercel build output. They need Google
Chrome (set `CHROME_PATH` if it is not at the Windows default path) and are run by hand, not in CI.

```bash
cd web/opening/e2e && npm ci

# 1. Serve the exact Vercel build with its vercel.json headers (local emulation of Vercel hosting)
(cd ../.. && npm run build:vercel)
node vercel-serve.js ../../dist ../../vercel.json 4173 &

# 2. Pages load with no console errors, CSP violations, third-party requests or overflow
node vercel-check.js http://127.0.0.1:4173/ http://127.0.0.1:4173/opening/

# 3. Interaction suites against the hosted page (each at 1440 and 390 px)
for s in opening modals console integration xss; do
  node smoke.js --url http://127.0.0.1:4173/opening/ --steps steps-$s.js --shots shots-$s --expect-offline
done

# 4. The same suites against the standalone single file (../../../opening/traceguard_opening.html,
#    rebuild it with `npm run build:opening:standalone` in web/)
for s in opening modals console integration xss; do
  node smoke.js --steps steps-$s.js --shots shots-standalone-$s --expect-offline
done
```

```bash
# 5. The split build in frontend/ (rebuild with `npm run build:opening:split` in web/)
(cd ../../../frontend && python -m http.server 5173) &
for s in opening modals console integration xss live; do
  node smoke.js --url http://localhost:5173/ --fractions 0 --steps steps-$s.js
done

# 6. Console view 06 against the services really running (make up, make agent)
LIVE_MODE=real node smoke.js --url http://localhost:5173/ --fractions 0 --steps steps-live.js
```

`steps-live.js` answers the API and agent with known payloads by default (`LIVE_MODE=mock`): it
checks rendering, HTML escaping, the approve and task-done calls, retries, the circuit breaker and
the no-backend state. `LIVE_MODE=real` only checks that real data arrives and renders.

`--expect-offline` ignores the refused requests to `http://localhost:8000`, which the suites make
on purpose to test the "backend unreachable" path. Headless Chrome renders WebGL in software
(SwiftShader), so it can log GPU "ReadPixels" performance warnings; those are not page errors.
