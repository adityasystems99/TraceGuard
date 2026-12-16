"""Aggregate results/<run>/*.json into one table (mean ± std over seeds) and plots.

Usage: python -m traceguard.results --run full
Writes results/<run>/results_table.md, results/<run>/summary.json, docs/figures/<run>_*.png
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from sklearn.metrics import precision_recall_curve

from traceguard import plotstyle
from traceguard.data.dataset import load
from traceguard.models.train import MODELS

METRICS = ["pr_auc", "roc_auc", "f1", "precision", "recall", "incident_recall",
           "median_lead_s", "false_alarms_per_hour", "root_cause_accuracy", "ttf_mae_s",
           "ttf_naive_mae_s"]
LABELS = {"slo_rule": "Static SLO-proximity rule", "zscore_rule": "Static z-score rule",
          "iforest": "Isolation Forest", "lstm": "LSTM", "gru": "GRU",
          "transformer": "Transformer (pre-trained + fine-tuned)",
          "transformer_nopretrain": "  ablation: no pre-training",
          "transformer_nograph": "  ablation: no call-graph attention"}


def collect(run: str) -> dict:
    by_model: dict = defaultdict(list)
    for f in sorted(Path("results", run).glob("*_s[0-9]*.json")):
        r = json.loads(f.read_text(encoding="utf-8"))
        by_model[r["model"]].append(r)
    summary: dict = {}
    for model, runs in by_model.items():
        info = [r.get("info", {}) for r in runs]
        summary[model] = {"seeds": [r["seed"] for r in runs], "params": info[0].get("params"),
                          "train_seconds": float(np.mean([i["train_seconds"] for i in info])),
                          "infer_ms_p50": float(np.mean([i.get("infer_ms_p50", np.nan)
                                                         for i in info])),
                          "infer_ms_p95": float(np.mean([i.get("infer_ms_p95", np.nan)
                                                         for i in info]))}
        for split in ("val", "test", "test_unseen"):
            summary[model][split] = {}
            for m in METRICS:
                vals = [r[split][m] for r in runs if split in r and r[split].get(m) is not None]
                summary[model][split][m] = ({"mean": float(np.mean(vals)),
                                             "std": float(np.std(vals)), "n": len(vals)}
                                            if vals else None)
            if runs and split in runs[0]:
                for k in ("incidents", "positives", "n", "root_cause_n", "ttf_n"):
                    summary[model][split][k] = runs[0][split].get(k)
    return summary


def fmt(v: dict | None, pct: bool = False, digits: int = 3) -> str:
    if v is None:
        return "-"
    if pct:
        s = f"{v['mean']:.0%}"
        return s + (f" ± {v['std']:.0%}" if v["n"] > 1 else "")
    s = f"{v['mean']:.{digits}f}"
    return s + (f" ± {v['std']:.{digits}f}" if v["n"] > 1 else "")


def table(summary: dict, split: str) -> list[str]:
    """Detection quality (window level) and operational metrics (incident level)."""
    rows = ["| model | AUPRC | AUROC | precision | recall | F1 | incidents warned | "
            "median lead (s) | false alarms / h |", "|---|---|---|---|---|---|---|---|---|"]
    for m in MODELS:
        if m not in summary or not summary[m].get(split):
            continue
        s = summary[m][split]
        rows.append(f"| {LABELS[m]} | {fmt(s['pr_auc'])} | {fmt(s['roc_auc'])} "
                    f"| {fmt(s['precision'])} | {fmt(s['recall'])} | {fmt(s['f1'])} "
                    f"| {fmt(s['incident_recall'], pct=True)} | {fmt(s['median_lead_s'], digits=0)}"
                    f" | {fmt(s['false_alarms_per_hour'], digits=1)} |")
    return rows


def ops_table(summary: dict, split: str) -> list[str]:
    rows = ["| model | root-cause accuracy (n) | time-to-failure MAE (s) | naive TTF MAE (s) | "
            "inference p50 / p95 (ms, 1 window) | train time (s) | params |",
            "|---|---|---|---|---|---|---|"]
    for m in MODELS:
        if m not in summary or not summary[m].get(split):
            continue
        s, g = summary[m][split], summary[m]
        rc = f"{fmt(s['root_cause_accuracy'], pct=True)} ({s.get('root_cause_n')})"
        rows.append(f"| {LABELS[m]} | {rc} | {fmt(s['ttf_mae_s'], digits=0)} "
                    f"| {fmt(s['ttf_naive_mae_s'], digits=0)} "
                    f"| {g['infer_ms_p50']:.2f} / {g['infer_ms_p95']:.2f} "
                    f"| {g['train_seconds']:.1f} | {g['params'] or '-'} |")
    return rows


def plot_pr_auc(summary: dict, path: Path) -> None:
    plotstyle.setup()
    models = [m for m in MODELS if m in summary]
    splits = [("test", "test (seen fault types)"), ("test_unseen", "test (unseen fault types)")]
    fig, axes = plt.subplots(1, 2, figsize=(11, 3.8), sharey=True)
    for ax, (split, title) in zip(axes, splits, strict=True):
        means = [summary[m][split]["pr_auc"]["mean"] if summary[m][split].get("pr_auc") else 0
                 for m in models]
        stds = [summary[m][split]["pr_auc"]["std"] if summary[m][split].get("pr_auc") else 0
                for m in models]
        y = np.arange(len(models))
        ax.barh(y, means, xerr=stds, color=[plotstyle.SERIES[i % 8] for i in range(len(models))],
                height=0.6, error_kw={"ecolor": plotstyle.TEXT2, "lw": 1})
        for yi, v in zip(y, means, strict=True):
            ax.text(v + 0.01, yi, f"{v:.2f}", va="center", fontsize=8, color=plotstyle.TEXT)
        ax.set_yticks(y, [LABELS[m].strip() for m in models])
        ax.invert_yaxis()
        ax.set_xlim(0, 1.05)
        ax.set_title(title)
        ax.set_xlabel("PR-AUC (mean ± std over seeds)")
        pos = summary[models[0]][split].get("positives")
        n = None
        if pos is not None:
            n = pos
        ax.grid(axis="y", visible=False)
        if n is not None:
            ax.annotate(f"{n} positive windows", (1.0, 0.0), xycoords="axes fraction",
                        ha="right", va="bottom", fontsize=7, color=plotstyle.TEXT2)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_pr_curves(run: str, ds: dict, summary: dict, path: Path) -> None:
    plotstyle.setup()
    fig, axes = plt.subplots(1, 2, figsize=(11, 4), sharey=True)
    y = ds["y"]
    for ax, split in zip(axes, ("test", "test_unseen"), strict=True):
        m = ds["masks"][split]
        for i, model in enumerate(MODELS):
            f = Path("data", run, "scores", f"{model}_s0.npy")
            if not f.exists() or model not in summary:
                continue
            s = np.load(f)[m]
            if y[m].sum() == 0:
                continue
            p, r, _ = precision_recall_curve(y[m], s)
            ax.plot(r, p, color=plotstyle.SERIES[i % 8], lw=1.6, label=LABELS[model].strip())
        base = y[m].mean() if m.sum() else 0
        ax.axhline(base, color="#999", ls=":", lw=1, label=f"chance ({base:.2f})")
        ax.set_title(f"Precision-recall, {split} (seed 0)")
        ax.set_xlabel("recall")
        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1.02)
    axes[0].set_ylabel("precision")
    axes[1].legend(loc="upper left", bbox_to_anchor=(1.02, 1))
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def plot_timeline(run: str, ds: dict, path: Path, model: str = "transformer") -> None:
    """Model score vs actual incidents across the test period."""
    f = Path("data", run, "scores", f"{model}_s0.npy")
    r = Path("results", run, f"{model}_s0.json")
    if not f.exists() or not r.exists():
        return
    plotstyle.setup()
    score = np.load(f)
    thr = json.loads(r.read_text(encoding="utf-8"))["threshold"]
    rng = ds["split_ranges"]["test"]
    t = (ds["times"][rng] - ds["times"][rng][0]) / 60
    fig, ax = plt.subplots(figsize=(12, 3.4))
    s = np.where(np.isfinite(score[rng]), score[rng], np.nan)
    ax.plot(t, s, color=plotstyle.SERIES[0], lw=1.2,
            label=f"{LABELS[model].strip()} score (seed 0)")
    ax.axhline(thr, color=plotstyle.SERIES[1], ls="--", lw=1,
               label="alert threshold (from cross-validation)")
    fail = ds["failing"][rng]
    ax.fill_between(t, 0, 1, where=fail, color=plotstyle.CRITICAL, alpha=0.25, lw=0,
                    transform=ax.get_xaxis_transform(), label="actual SLO incident")
    for e in ds["episodes"]:
        a = (e["start"] - ds["times"][rng][0]) / 60
        if 0 <= a <= t[-1]:
            ax.annotate(e["fault"], (a, 1.01), xycoords=("data", "axes fraction"), fontsize=6,
                        rotation=90, va="bottom", color=plotstyle.TEXT2)
    ax.set_ylim(0, 1.02)
    ax.set_xlabel("minutes into the test period")
    ax.set_ylabel("failure probability")
    ax.legend(ncol=3, loc="upper left", bbox_to_anchor=(0, -0.2))
    fig.savefig(path)
    plt.close(fig)


def protocol_note(run: str) -> str:
    """Describe how epochs and thresholds were chosen, from the results' own info field."""
    infos = [json.loads(f.read_text(encoding="utf-8")).get("info", {})
             for f in Path("results", run).glob("*_s[0-9].json")]
    if any(i.get("protocol") for i in infos):
        return ("Protocol: forward-chaining cross-validation on the train+val period picks the "
                "number of epochs (neural models) and every model's alert threshold (max F1 on "
                "the out-of-fold windows); the threshold is then frozen for the test period.")
    return ("Protocol v1 (superseded): one validation split; early stopping and the alert "
            "threshold (max F1) were both chosen on it.")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console
    p = argparse.ArgumentParser()
    p.add_argument("--run", default="full")
    p.add_argument("--no-plots", action="store_true", help="write the tables only")
    a = p.parse_args()
    summary = collect(a.run)
    out = Path("results", a.run)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    note = protocol_note(a.run)
    val_title = ("Cross-validation, out-of-fold (train+val period)" if "cross-validation" in note
                 else "Validation split")
    lines = [f"# Results: run `{a.run}`", "",
             "Generated by `python -m traceguard.results` from `results/" + a.run + "/*.json`.",
             "Mean ± std over seeds (rules are deterministic, so they have one run).",
             note, ""]
    for split, title in (("test", "Test, seen fault types"),
                         ("test_unseen", "Test, unseen fault types (held out)"),
                         ("val", val_title)):
        lines += [f"## {title}", ""] + table(summary, split) + [""] + ops_table(summary, split) + [
            "", "Root-cause accuracy: share of warned, fault-caused incidents where the suspected "
            "service at the first alert is the injected target (chance = 1/10). TTF is predicted "
            "only by the Transformer family; the naive baseline always predicts the median "
            "training TTF.", ""]
    (out / "results_table.md").write_text("\n".join(lines), encoding="utf-8")
    if a.no_plots:
        return
    figs = Path("docs/figures")
    figs.mkdir(parents=True, exist_ok=True)
    plot_pr_auc(summary, figs / f"{a.run}_pr_auc.png")
    ds = load(Path("data", a.run))
    plot_pr_curves(a.run, ds, summary, figs / f"{a.run}_pr_curves.png")
    plot_timeline(a.run, ds, figs / f"{a.run}_test_timeline.png")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
