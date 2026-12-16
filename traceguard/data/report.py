"""Dataset report: counts, class balance, fault breakdown, SLO, split ranges, example timelines.

Usage: python -m traceguard.data.report --run full
Writes results/<run>/dataset_report.md, results/<run>/dataset_stats.json, docs/figures/<run>_*.png
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from traceguard import plotstyle
from traceguard.data.dataset import FEATURES, SERVICES, load
from traceguard.evaluation import incident_starts

FE = SERVICES.index("frontend")


def per_fault_table(ds: dict, window_s: int = 10) -> list[dict]:
    """For every fault type: episodes, how many caused an incident, time to first breach."""
    times, failing, ep_idx = ds["times"], ds["failing"], ds["ep_idx"]
    rows: dict[str, dict] = {}
    for k, e in enumerate(ds["episodes"]):
        r = rows.setdefault(e["fault"], {"fault": e["fault"], "episodes": 0, "with_incident": 0,
                                        "ttb": []})
        r["episodes"] += 1
        m = np.flatnonzero((ep_idx == k) & failing)
        if len(m):
            r["with_incident"] += 1
            r["ttb"].append(float(times[m[0]] + window_s - e["start"]))  # breach seen by window end
    out = []
    for r in rows.values():
        ttb = r.pop("ttb")
        r["median_s_to_first_breach"] = float(np.median(ttb)) if ttb else None
        out.append(r)
    return sorted(out, key=lambda r: r["fault"])


def split_time_ranges(ds: dict, window_s: int) -> tuple[dict, dict]:
    """Start/end time of each split; raises if any two splits overlap in time."""
    ranges = {}
    for k, rng_mask in ds["split_ranges"].items():
        idx = np.flatnonzero(rng_mask)
        if len(idx):
            ranges[k] = (int(ds["times"][idx[0]]), int(ds["times"][idx[-1]]) + window_s)
    order = sorted(ranges.items(), key=lambda kv: kv[1][0])
    gaps = {}
    for (a, (_, a_end)), (b, (b_start, _)) in zip(order, order[1:], strict=False):
        assert a_end <= b_start, f"time overlap between {a} and {b}"
        gaps[f"{a}->{b}"] = b_start - a_end
    return {k: {"start": v[0], "end": v[1]} for k, v in ranges.items()}, gaps


def stats(ds: dict) -> dict:
    w = ds["config"]["window_s"]
    T = len(ds["times"])
    starts = incident_starts(ds["failing"])
    ranges, gaps = split_time_ranges(ds, w)
    s = {"windows": T, "hours": T * w / 3600, "present_fraction": float(ds["present"].mean()),
         "failing_windows": int(ds["failing"].sum()), "incidents": int(len(starts)),
         "raw_breach_windows": int(ds["raw_breach"].sum()),
         "episodes": len(ds["episodes"]), "slo": ds["slo"],
         "lookback_s": ds["config"]["lookback"] * w, "horizon_s": ds["config"]["horizon"] * w,
         "splits": {}, "per_fault": per_fault_table(ds), "incidents_by_cause": {},
         "split_time_ranges": ranges, "split_gaps_s": gaps}
    for k, m in ds["masks"].items():
        n, pos = int(m.sum()), int(ds["y"][m].sum())
        rng = np.flatnonzero(m)
        s["splits"][k] = {"samples": n, "positives": pos, "negatives": n - pos,
                          "positive_rate": pos / n if n else None,
                          "hours_span": float((rng.max() - rng.min() + 1) * w / 3600) if n else 0}
    for t in starts:
        cause = ds["ftype"][t] or "none (no fault active)"
        s["incidents_by_cause"][cause] = s["incidents_by_cause"].get(cause, 0) + 1
    return s


def plot_overview(ds: dict, path: Path) -> None:
    plotstyle.setup()
    t = (ds["times"] - ds["times"][0]) / 3600
    p99 = ds["X_raw"][:, FE, FEATURES.index("srv_p99")]
    fig, ax = plt.subplots(figsize=(12, 3.6))
    ax.plot(t, p99, color=plotstyle.TEXT2, lw=0.8, label="frontend p99 (ms)")
    seen = set()
    for e in ds["episodes"]:
        a = (e["start"] - ds["times"][0]) / 3600
        b = (e["end"] - ds["times"][0]) / 3600
        lab = e["fault"] if e["fault"] not in seen else None
        seen.add(e["fault"])
        ax.axvspan(a, b, color=plotstyle.FAULT_COLORS.get(e["fault"], "#999"), alpha=0.25,
                   lw=0, label=lab)
    f = ds["failing"]
    ax.scatter(t[f], np.full(f.sum(), ds["slo"]["p99_ms"] * 1.6), s=6, color=plotstyle.CRITICAL,
               marker="|", label="SLO incident window")
    ax.axhline(ds["slo"]["p99_ms"], color=plotstyle.CRITICAL, ls="--", lw=1, label="p99 SLO")
    for name, rng in ds["split_ranges"].items():
        idx = np.flatnonzero(rng)
        if len(idx):
            ax.annotate(name, (t[idx[0]], 1.0), xycoords=("data", "axes fraction"),
                        fontsize=8, color=plotstyle.TEXT2, va="bottom")
            ax.axvline(t[idx[0]], color="#999", lw=0.8)
    ax.set_yscale("symlog", linthresh=100)
    ax.set_ylim(bottom=0)  # latency is never negative
    ax.set_xlabel("hours since start")
    ax.set_ylabel("frontend p99 latency (ms)")
    ax.set_title("Collected data: frontend latency, injected faults and SLO incidents", pad=14)
    ax.legend(ncol=4, loc="upper left", bbox_to_anchor=(0, -0.22))
    fig.savefig(path)
    plt.close(fig)


def plot_examples(ds: dict, path: Path) -> None:
    """One example episode per fault type: frontend p99, error rate, traffic around it."""
    plotstyle.setup()
    by_type: dict[str, int] = {}
    for k, e in enumerate(ds["episodes"]):
        if e["fault"] not in by_type and ((ds["ep_idx"] == k) & ds["failing"]).any():
            by_type[e["fault"]] = k
    for k, e in enumerate(ds["episodes"]):
        by_type.setdefault(e["fault"], k)
    types = sorted(by_type)
    if not types:
        return
    fig, axes = plt.subplots(3, len(types), figsize=(3.2 * len(types), 6.5), squeeze=False,
                             sharex="col")
    for j, ft in enumerate(types):
        e = ds["episodes"][by_type[ft]]
        m = (ds["times"] >= e["start"] - 180) & (ds["times"] <= e["end"] + 240)
        tt = (ds["times"][m] - e["start"]) / 60
        color = plotstyle.FAULT_COLORS.get(ft, plotstyle.SERIES[0])
        for i, (feat, lab) in enumerate((("srv_p99", "p99 ms"), ("srv_err", "error rate"),
                                         ("srv_count", "requests / 10 s"))):
            ax = axes[i, j]
            ax.plot(tt, ds["X_raw"][m, FE, FEATURES.index(feat)], color=color)
            ax.axvspan(0, (e["end"] - e["start"]) / 60, color=color, alpha=0.12, lw=0)
            fm = ds["failing"][m]
            if fm.any():
                ax.scatter(tt[fm], np.zeros(fm.sum()), color=plotstyle.CRITICAL, marker="|",
                           s=30, label="incident")
            if i == 0:
                ax.set_title(f"{ft} on {e['target']}")
                ax.axhline(ds["slo"]["p99_ms"], color=plotstyle.CRITICAL, ls="--", lw=1)
            if j == 0:
                ax.set_ylabel(f"frontend {lab}")
            if i == 2:
                ax.set_xlabel("minutes from fault start")
    fig.suptitle("One episode per fault type (shaded = fault active; red ticks = SLO incident; "
                 "dashed = p99 SLO)", y=1.0)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def write_markdown(s: dict, run: str, path: Path) -> None:
    L = [f"# Dataset report: run `{run}`", "",
         "Generated by `python -m traceguard.data.report`. Every number below is computed from",
         f"`data/{run}/dataset.npz`.", "",
         "## Overview", "",
         "| quantity | value |", "|---|---|",
         f"| windows (10 s) | {s['windows']} |",
         f"| duration | {s['hours']:.2f} h |",
         f"| windows observed (no collector gap) | {s['present_fraction']:.1%} |",
         f"| fault episodes | {s['episodes']} |",
         f"| SLO incidents (breach >= 2 consecutive windows) | {s['incidents']} |",
         f"| failing windows | {s['failing_windows']} |",
         f"| input length (lookback) | {s['lookback_s']} s |",
         f"| prediction horizon | {s['horizon_s']} s |", "",
         "## SLO (failure definition)", "",
         "Thresholds come from fault-free windows in the training period only.", "",
         f"- frontend p99 latency > **{s['slo']['p99_ms']:.0f} ms** "
         f"(normal median p99 = {s['slo']['normal_median_p99_ms']:.0f} ms), or",
         f"- frontend error rate > **{s['slo']['error_rate']:.0%}**, or",
         f"- frontend traffic < **{s['slo']['min_count']:.0f} requests / 10 s** "
         f"(40% of the normal median {s['slo']['normal_median_count']:.0f}).", "",
         "## Splits (time-ordered, with gaps; positive = failure within the horizon)", "",
         "| split | samples | positives | negatives | positive rate | span (h) |",
         "|---|---|---|---|---|---|"]
    for k, v in s["splits"].items():
        pr = f"{v['positive_rate']:.1%}" if v["positive_rate"] is not None else "-"
        L.append(f"| {k} | {v['samples']} | {v['positives']} | {v['negatives']} | {pr} "
                 f"| {v['hours_span']:.2f} |")
    L += ["", "Split time ranges (unix seconds). The report fails to build if any two overlap:", ""]
    for k, v in s["split_time_ranges"].items():
        L.append(f"- {k}: {v['start']} → {v['end']}")
    L.append(f"- gaps between splits (s): {s['split_gaps_s']}")
    L += ["", "`test` contains only seen fault types; `test_unseen` only fault types that never",
          "appear in train or val. Windows already failing are excluded (that would be detection,",
          "not prediction).", "",
          "## Fault episodes by type", "",
          "| fault | episodes | caused an incident | median time to first breach (s) |",
          "|---|---|---|---|"]
    for r in s["per_fault"]:
        ttb = r["median_s_to_first_breach"]
        ttb_s = f"{ttb:.0f}" if ttb is not None else "-"
        L.append(f"| {r['fault']} | {r['episodes']} | {r['with_incident']} | {ttb_s} |")
    L += ["", "## Incidents by cause", "", "| cause | incidents |", "|---|---|"]
    for k, v in sorted(s["incidents_by_cause"].items()):
        L.append(f"| {k} | {v} |")
    L += ["", "## Figures", "",
          f"![overview](../../docs/figures/{run}_overview.png)", "",
          f"![examples](../../docs/figures/{run}_examples.png)", ""]
    path.write_text("\n".join(L), encoding="utf-8")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console
    p = argparse.ArgumentParser()
    p.add_argument("--run", default="full")
    a = p.parse_args()
    ds = load(Path("data") / a.run)
    out = Path("results") / a.run
    figs = Path("docs/figures")
    out.mkdir(parents=True, exist_ok=True)
    figs.mkdir(parents=True, exist_ok=True)
    s = stats(ds)
    (out / "dataset_stats.json").write_text(json.dumps(s, indent=2), encoding="utf-8")
    plot_overview(ds, figs / f"{a.run}_overview.png")
    plot_examples(ds, figs / f"{a.run}_examples.png")
    write_markdown(s, a.run, out / "dataset_report.md")
    print((out / "dataset_report.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
