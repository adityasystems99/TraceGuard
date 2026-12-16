"""Train and evaluate every model on the same dataset, splits and metrics.

Usage:
  python -m traceguard.models.train --run short --models all --seeds 0
  python -m traceguard.models.train --run full --models transformer --seeds 0 1 2

Results go to results/<run>/<model>_s<seed>.json; per-window scores to data/<run>/scores/.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
from torch import nn

from traceguard.data.dataset import load
from traceguard.evaluation import (
    choose_threshold,
    event_metrics,
    root_cause_metrics,
    time_to_failure,
    ttf_metrics,
    window_metrics,
)
from traceguard.models.baselines import IForestModel, max_zscore_score, slo_proximity_score
from traceguard.models.neural import CallGraphTransformer, RNNClassifier, n_params

TTF_MAX_WINDOWS = 30  # time-to-failure is learned/evaluated for failures within 5 minutes
MODELS = ["slo_rule", "zscore_rule", "iforest", "lstm", "gru", "transformer",
          "transformer_nopretrain", "transformer_nograph"]
EVAL_SPLITS = ["val", "test", "test_unseen"]


# ---------------------------------------------------------------- data helpers
def scorable_index(present: np.ndarray, lookback: int) -> np.ndarray:
    """Windows with a full, gap-free input history (these can be scored)."""
    csum = np.concatenate([[0], np.cumsum(present)])
    t = np.arange(lookback - 1, len(present))
    return t[csum[t + 1] - csum[t + 1 - lookback] == lookback]


def make_windows(X: np.ndarray, idx: np.ndarray, lookback: int) -> np.ndarray:
    offs = np.arange(-lookback + 1, 1)
    return X[idx[:, None] + offs[None, :]]  # [n, L, N, F]


def batches(n: int, size: int, rng: np.random.Generator | None = None):
    order = rng.permutation(n) if rng is not None else np.arange(n)
    for i in range(0, n, size):
        yield order[i:i + size]


@torch.no_grad()
def predict_ttf(model: CallGraphTransformer, Xw: np.ndarray, size: int = 512) -> np.ndarray:
    """Predicted seconds to failure."""
    model.eval()
    out = [model.forward_both(torch.from_numpy(Xw[b]))[1].numpy() for b in batches(len(Xw), size)]
    return np.clip(np.concatenate(out), 0, None) * 60.0 if out else np.zeros(0)


def latency_ms(fn, x_one, repeats: int = 200) -> dict:
    """Wall time of scoring ONE window (batch size 1), like live serving does."""
    for _ in range(10):
        fn(x_one)
    ts = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn(x_one)
        ts.append((time.perf_counter() - t0) * 1000)
    return {"infer_ms_p50": float(np.percentile(ts, 50)),
            "infer_ms_p95": float(np.percentile(ts, 95))}


@torch.no_grad()
def predict(model: nn.Module, Xw: np.ndarray, size: int = 512) -> np.ndarray:
    model.eval()
    out = [torch.sigmoid(model(torch.from_numpy(Xw[b]))).numpy() for b in batches(len(Xw), size)]
    return np.concatenate(out) if out else np.zeros(0)


# ---------------------------------------------------------------- training loops
def pretrain(model: CallGraphTransformer, Xw: np.ndarray, epochs: int, seed: int,
             mask_ratio: float = 0.3, lr: float = 1e-3, log=print) -> list[float]:
    """Self-supervised masked reconstruction: hide random (time, service) tokens and make the
    encoder predict their features from the rest. No labels needed."""
    rng = np.random.default_rng(seed)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    losses = []
    for ep in range(epochs):
        model.train()
        total, n = 0.0, 0
        for b in batches(len(Xw), 64, rng):
            x = torch.from_numpy(Xw[b])
            m = torch.rand(x.shape[:3]) < mask_ratio
            loss = ((model.reconstruct(x, m) - x) ** 2).mean(-1)[m].mean()
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            total += loss.item() * len(b)
            n += len(b)
        losses.append(total / n)
        if ep % 5 == 0 or ep == epochs - 1:
            log(f"  pretrain epoch {ep:3d} recon_mse={losses[-1]:.4f}")
    return losses


def finetune(model: nn.Module, Xtr, ytr, Xva, yva, epochs: int, seed: int, lr: float = 1e-3,
             patience: int = 8, log=print, ttf_tr: np.ndarray | None = None,
             ttf_weight: float = 0.3) -> dict:
    """Supervised training with class-balanced BCE; keep the epoch with the best val PR-AUC."""
    from sklearn.metrics import average_precision_score

    rng = np.random.default_rng(seed)
    pos = max(float(ytr.sum()), 1.0)
    pos_weight = torch.tensor((len(ytr) - pos) / pos)
    lossf = nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    best, best_state, bad, hist = -1.0, None, 0, []
    for ep in range(epochs):
        model.train()
        for b in batches(len(Xtr), 64, rng):
            x, y = torch.from_numpy(Xtr[b]), torch.from_numpy(ytr[b].astype(np.float32))
            if ttf_tr is not None:
                logit, ttf_min = model.forward_both(x)
                loss = lossf(logit, y)
                tt = torch.from_numpy(ttf_tr[b].astype(np.float32)) / 60.0
                has = torch.isfinite(tt)
                if has.any():
                    loss = loss + ttf_weight * nn.functional.huber_loss(ttf_min[has], tt[has])
            else:
                loss = lossf(model(x), y)
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
        pva = predict(model, Xva)
        ap = average_precision_score(yva, pva) if 0 < yva.sum() < len(yva) else 0.0
        hist.append(ap)
        if ap > best:
            best, bad = ap, 0
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
        else:
            bad += 1
        if ep % 5 == 0:
            log(f"  epoch {ep:3d} val_pr_auc={ap:.4f}")
        if bad >= patience:
            break
    if best_state is not None:
        model.load_state_dict(best_state)
    return {"best_val_pr_auc": best, "epochs_run": len(hist), "val_history": hist}


# ---------------------------------------------------------------- one experiment
def run_one(name: str, ds: dict, seed: int, epochs: int, pre_epochs: int, log=print):
    torch.manual_seed(seed)
    np.random.seed(seed)
    cfg = ds["config"]
    L = cfg["lookback"]
    X, y, masks = ds["X"], ds["y"].astype(np.int64), ds["masks"]
    T = len(y)
    idx_all = scorable_index(ds["present"], L)
    score = np.full(T, -np.inf)
    ttf_pred = np.full(T, np.nan)
    ttf_true = time_to_failure(ds["failing"], cfg["window_s"], TTF_MAX_WINDOWS)
    info: dict = {}
    t0 = time.time()
    x_one_idx = idx_all[:1]

    if name == "slo_rule":
        score[idx_all] = slo_proximity_score(ds["X_raw"], ds["slo"])[idx_all]
        info |= latency_ms(lambda i: slo_proximity_score(ds["X_raw"][i], ds["slo"]), x_one_idx)
    elif name == "zscore_rule":
        score[idx_all] = max_zscore_score(X)[idx_all]
        info |= latency_ms(lambda i: max_zscore_score(X[i]), x_one_idx)
    elif name == "iforest":
        normal = np.flatnonzero(masks["train"] & (ds["ep_idx"] < 0) & (y == 0))
        normal = normal[normal >= 2]
        m = IForestModel(seed=seed).fit(X, normal)
        score[idx_all] = m.score(X, idx_all)
        info |= latency_ms(lambda i: m.score(X, i), x_one_idx, repeats=50)
    else:
        tr, va = np.flatnonzero(masks["train"]), np.flatnonzero(masks["val"])
        Xtr, Xva = make_windows(X, tr, L), make_windows(X, va, L)
        N, F = X.shape[1], X.shape[2]
        if name in ("lstm", "gru"):
            model = RNNClassifier(N, F, cell=name)
        else:
            adj = torch.from_numpy(ds["adj"])
            model = CallGraphTransformer(N, F, L, adj, use_graph=(name != "transformer_nograph"))
            if name in ("transformer", "transformer_nograph"):
                # pre-train on every scorable window of the training period (labels unused)
                pre_idx = idx_all[ds["split_ranges"]["train"][idx_all]]
                info["pretrain_windows"] = int(len(pre_idx))
                info["pretrain_loss"] = pretrain(model, make_windows(X, pre_idx, L),
                                                 pre_epochs, seed, log=log)
        info["params"] = n_params(model)
        log(f"  {name}: {info['params']} params, train={len(tr)} val={len(va)}")
        is_tf = isinstance(model, CallGraphTransformer)
        info |= finetune(model, Xtr, y[tr], Xva, y[va], epochs, seed, log=log,
                         ttf_tr=ttf_true[tr] if is_tf else None)
        Xall = make_windows(X, idx_all, L)
        score[idx_all] = predict(model, Xall)
        if is_tf:
            ttf_pred[idx_all] = predict_ttf(model, Xall)
        model.eval()
        with torch.no_grad():
            info |= latency_ms(lambda xb: model(xb), torch.from_numpy(Xall[:1]))
        info["model"] = model

    info["train_seconds"] = time.time() - t0
    val = masks["val"]
    thr = choose_threshold(y[val], score[val])
    results = {"model": name, "seed": seed, "threshold": thr}
    naive_ttf = float(np.nanmedian(ttf_true[masks["train"]])) \
        if np.isfinite(ttf_true[masks["train"]]).any() else None
    targets = [e["target"] for e in ds["episodes"]]
    for split in EVAL_SPLITS:
        m = masks[split]
        if m.sum() == 0:
            continue
        results[split] = window_metrics(y[m], score[m], thr) | event_metrics(
            score, ds["failing"], m, thr, cfg["horizon"], cfg["window_s"]) | root_cause_metrics(
            score, ds["failing"], m, thr, cfg["horizon"], X, ds["ep_idx"], targets,
            list(ds["services"])) | ttf_metrics(ttf_pred, ttf_true, m, naive_ttf)
    return results, score, info


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console
    p = argparse.ArgumentParser()
    p.add_argument("--run", default="full")
    p.add_argument("--models", nargs="+", default=["all"])
    p.add_argument("--seeds", nargs="+", type=int, default=[0])
    p.add_argument("--epochs", type=int, default=60)
    p.add_argument("--pre-epochs", type=int, default=40)
    p.add_argument("--threads", type=int, default=8)
    p.add_argument("--tag", default="",
                   help="output-dir suffix: 'smoke' -> results/<run>-smoke (same data)")
    a = p.parse_args()
    torch.set_num_threads(a.threads)
    run_dir = Path("data") / a.run
    ds = load(run_dir)
    names = MODELS if a.models == ["all"] else a.models
    out = f"{a.run}-{a.tag}" if a.tag else a.run
    suffix = f"-{a.tag}" if a.tag else ""
    res_dir, score_dir, model_dir = (Path("results") / out, run_dir / f"scores{suffix}",
                                     Path("models") / out)
    for d in (res_dir, score_dir, model_dir):
        d.mkdir(parents=True, exist_ok=True)
    deterministic = {"slo_rule", "zscore_rule"}
    for name in names:
        for seed in ([0] if name in deterministic else a.seeds):
            print(f"== {name} seed={seed}", flush=True)
            results, score, info = run_one(name, ds, seed, a.epochs, a.pre_epochs,
                                           log=lambda s: print(s, flush=True))
            model = info.pop("model", None)
            results["info"] = info
            (res_dir / f"{name}_s{seed}.json").write_text(json.dumps(results, indent=2),
                                                          encoding="utf-8")
            np.save(score_dir / f"{name}_s{seed}.npy", score)
            if model is not None:
                torch.save({"state_dict": model.state_dict(), "name": name,
                            "threshold": results["threshold"]}, model_dir / f"{name}_s{seed}.pt")
            for split in EVAL_SPLITS:
                r = results.get(split, {})
                print(f"   {split:12s} pr_auc={r.get('pr_auc')} f1={r.get('f1', 0):.3f} "
                      f"inc_recall={r.get('incident_recall')} lead={r.get('median_lead_s')} "
                      f"fa/h={r.get('false_alarms_per_hour')}", flush=True)


if __name__ == "__main__":
    main()
