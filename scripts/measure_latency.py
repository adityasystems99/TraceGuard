"""Measure serving latency of the running TraceGuard API and write results/latency.json.

Three numbers, all measured against the live container (make up must be running):
  * POST /predict round trip: HTTP + JSON parsing + model, using real test windows.
  * model-only time inside the container (the inference_seconds field it returns).
  * GET /predict round trip: what Grafana and the web dashboard poll.
The first 20 requests are a warm-up and are not counted.
"""

import argparse
import json
import platform
import sys
import time
from pathlib import Path

import httpx
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from traceguard.data import dataset as D  # noqa: E402


def pct(xs, q):
    return round(float(np.percentile(np.asarray(xs) * 1000, q)), 3)


def summary(xs):
    return {"n": len(xs), "p50_ms": pct(xs, 50), "p95_ms": pct(xs, 95), "p99_ms": pct(xs, 99),
            "mean_ms": round(float(np.mean(xs) * 1000), 3)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--run", default="full")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--out", default="results/latency.json")
    a = ap.parse_args()

    health = httpx.get(f"{a.api}/health", timeout=5).json()
    lookback = health["lookback"]
    ds = D.load(Path("data") / a.run)
    X = ds["X_raw"]
    rng = np.random.default_rng(0)
    ends = rng.integers(lookback - 1, len(X), size=a.n + 20)

    s = httpx.Client()
    post_rt, model_t, get_rt = [], [], []
    for i, t in enumerate(ends):
        body = {"windows": np.nan_to_num(X[t - lookback + 1:t + 1]).tolist()}
        t0 = time.perf_counter()
        r = s.post(f"{a.api}/predict", json=body, timeout=10)
        dt = time.perf_counter() - t0
        r.raise_for_status()
        if i >= 20:
            post_rt.append(dt)
            model_t.append(r.json()["inference_seconds"])
    for i in range(a.n + 20):
        t0 = time.perf_counter()
        r = s.get(f"{a.api}/predict", timeout=10)
        dt = time.perf_counter() - t0
        if r.status_code == 200 and i >= 20:
            get_rt.append(dt)

    out = {
        "api": a.api, "model": health["model"], "lookback_windows": lookback,
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": f"{platform.system()} {platform.machine()}, client on the same machine",
        "post_predict_roundtrip": summary(post_rt),
        "model_inference_in_container": summary(model_t),
        "get_predict_roundtrip": summary(get_rt) if get_rt else None,
    }
    Path(a.out).write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
