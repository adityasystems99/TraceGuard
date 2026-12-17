"""Export REAL artifacts of a run into web/public/data/ for the dashboard's "Recorded run" mode.

Everything written here is read from results/<run>/ and data/<run>/ (produced by the pipeline);
nothing is simulated. Every file carries a `provenance` block naming its source.

Usage: python scripts/export_dashboard_data.py --run full
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from traceguard.data.dataset import FEATURES, SERVICES, load  # noqa: E402
from traceguard.models.train import MODELS  # noqa: E402
from traceguard.rootcause import service_risk  # noqa: E402

FE = SERVICES.index("frontend")


def clean(x):
    """JSON-safe: NaN/inf -> None, numpy -> python, rounded floats."""
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [clean(v) for v in x]
    if isinstance(x, np.ndarray):
        return clean(x.tolist())
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, float | np.floating):
        return None if not np.isfinite(x) else round(float(x), 4)
    return x


def write(out: Path, name: str, payload: dict, source: str, run: str,
          kind: str = "recorded") -> None:
    payload = {"provenance": {"kind": kind, "run": run, "source": source,
                              "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")},
               **payload}
    (out / name).write_text(json.dumps(clean(payload), separators=(",", ":")), encoding="utf-8")
    print(f"wrote {out / name} ({(out / name).stat().st_size // 1024} KB)")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--run", default="full")
    p.add_argument("--out", type=Path, default=ROOT / "web/public/data")
    a = p.parse_args()
    run_dir, res_dir = ROOT / "data" / a.run, ROOT / "results" / a.run
    out = a.out
    out.mkdir(parents=True, exist_ok=True)
    ds = load(run_dir)
    times = ds["times"]
    W = int(ds["config"]["window_s"])

    # ---------- meta: dataset report numbers, SLO, call graph
    stats = json.loads((res_dir / "dataset_stats.json").read_text(encoding="utf-8"))
    run_meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    adj = ds["adj"]
    edges = [{"from": SERVICES[i], "to": SERVICES[j]}
             for i in range(len(SERVICES)) for j in range(len(SERVICES)) if adj[i, j] > 0]
    write(out, "meta.json", {"dataset": stats, "collection": run_meta, "services": SERVICES,
                             "features": FEATURES, "call_graph": edges,
                             "config": ds["config"]},
          f"results/{a.run}/dataset_stats.json + data/{a.run}/meta.json", a.run)

    # ---------- model results
    summary = json.loads((res_dir / "summary.json").read_text(encoding="utf-8"))
    write(out, "results.json", {"models": [m for m in MODELS if m in summary],
                                "summary": summary},
          f"results/{a.run}/summary.json", a.run)

    # ---------- timeline of the test period: series + model scores + faults
    rng = ds["split_ranges"]["test"]
    idx = np.flatnonzero(rng)
    scores, thresholds = {}, {}
    for m in MODELS:
        f = run_dir / "scores" / f"{m}_s0.npy"
        r = res_dir / f"{m}_s0.json"
        if f.exists() and r.exists():
            s = np.load(f)[idx]
            if m == "slo_rule":   # unbounded ratio: show capped at 2x the SLO
                s = np.minimum(s, 2.0)
            scores[m] = s
            thresholds[m] = json.loads(r.read_text(encoding="utf-8"))["threshold"]
    t0, t1 = times[idx[0]], times[idx[-1]] + W
    episodes = [e for e in ds["episodes"] if e["end"] >= t0 and e["start"] <= t1]
    X_raw = ds["X_raw"]
    write(out, "timeline.json", {
        "window_s": W, "t": times[idx],
        "frontend_p99_ms": X_raw[idx, FE, FEATURES.index("srv_p99")],
        "frontend_error_rate": X_raw[idx, FE, FEATURES.index("srv_err")],
        "frontend_rps": X_raw[idx, FE, FEATURES.index("srv_count")] / W,
        "present": ds["present"][idx], "failing": ds["failing"][idx],
        "seen_mask": ds["masks"]["test"][idx], "unseen_mask": ds["masks"]["test_unseen"][idx],
        "scores": scores, "thresholds": thresholds, "episodes": episodes,
        "slo": ds["slo"], "unseen_types": ds["unseen"]},
        f"data/{a.run}/dataset.npz + data/{a.run}/scores/*_s0.npy (test period)", a.run)

    # ---------- per-service risk over the test period
    risk = np.stack([service_risk(ds["X"][t]) for t in idx])  # [n, N]
    write(out, "service_risk.json", {"t": times[idx], "services": SERVICES,
                                     "risk": risk.round(2)},
          f"data/{a.run}/dataset.npz (robust z of latency/error, test period)", a.run)

    # ---------- sample trace windows: the 18 windows before the first warned incident
    tf = scores.get("transformer")
    sample = None
    if tf is not None:
        fail = ds["failing"][idx]
        starts = [i for i in range(1, len(fail)) if fail[i] and not fail[i - 1]]
        for s_i in starts:
            lo = max(0, s_i - ds["config"]["horizon"])
            if (tf[lo:s_i] >= thresholds["transformer"]).any():
                g = idx[s_i]
                L = ds["config"]["lookback"]
                win = list(range(max(0, g - L), g + 3))
                sample = {"incident_start": int(times[g]), "t": times[win],
                          "frontend_p99_ms": X_raw[win, FE, FEATURES.index("srv_p99")],
                          "per_service": {s: {f: X_raw[win, i, FEATURES.index(f)]
                                              for f in ("srv_p95", "in_p95", "srv_err",
                                                        "in_err", "srv_count", "in_count")}
                                          for i, s in enumerate(SERVICES)}}
                break
    write(out, "sample_windows.json", {"sample": sample},
          f"data/{a.run}/dataset.npz (raw 10 s window aggregates)", a.run)

    # ---------- demo runs (if any) and interview notes
    demo_dir = ROOT / "results/demo"
    demos = sorted(demo_dir.glob("*[0-9].json")) if demo_dir.exists() else []
    demo_list = [json.loads(f.read_text(encoding="utf-8")) for f in demos[-3:]]
    write(out, "demo_runs.json", {"runs": demo_list}, "results/demo/*.json", a.run)
    # ---------- incident agent: incidents recorded during live demo runs
    live = sorted((ROOT / "results/live").glob("*_incident.json"))
    write(out, "incidents.json",
          {"incidents": [json.loads(f.read_text(encoding="utf-8")) for f in live]},
          "results/live/*_incident.json (agent service during make demo runs)", a.run)

    # ---------- RefundGuard: SYNTHETIC claims (there is no real claims data)
    rg = ROOT / "results/refundguard"
    if (rg / "report.json").exists():
        write(out, "refundguard.json",
              {"report": json.loads((rg / "report.json").read_text(encoding="utf-8")),
               "queue": json.loads((rg / "review_queue.json").read_text(encoding="utf-8"))},
              "results/refundguard/report.json + review_queue.json (synthetic claims)", a.run,
              kind="synthetic")
    # ---------- evaluation report (make eval); its RefundGuard part is synthetic, labelled inside
    ev = ROOT / "results/eval/report.json"
    if ev.exists():
        write(out, "eval.json", {"report": json.loads(ev.read_text(encoding="utf-8"))},
              "results/eval/report.json (make eval)", a.run)
    shutil.copy(ROOT / "docs/INTERVIEW_NOTES.md", out / "interview_notes.md")
    print("copied interview notes")


if __name__ == "__main__":
    main()
