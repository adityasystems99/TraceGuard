"""Train and evaluate every model on the same dataset, splits and metrics.

Usage:
  python -m traceguard.models.train --run short --models all --seeds 0
  python -m traceguard.models.train --run full --models transformer --seeds 0 1 2

Results go to results/<run>/<model>_s<seed>.json; per-window scores to data/<run>/scores/.

Protocol (identical for every model, never touches the test period):
  * "dev" period = train + val splits (first 70% of the run, unseen fault types excluded).
  * Forward-chaining cross-validation on dev: 5 time blocks; fold k trains on blocks < k
    (minus a gap of lookback+horizon windows) and validates on block k, for k = 2, 3, 4.
  * Neural models: the number of epochs is the argmax of the mean fold PR-AUC curve; the final
    model is retrained on all of dev for that many epochs. Out-of-fold (OOF) scores are kept.
  * The alert threshold of every model is chosen on the OOF blocks (max F1); "val" metrics in
    the results are those OOF metrics.
  * Training loss skips "signal-free" positives: windows labelled positive only because a fault
    that has not started yet will break the SLO (nothing in the input can predict it).
    Evaluation labels are unchanged.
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


def dev_folds(dev_idx: np.ndarray, gap: int, n_blocks: int = 5, first_val: int = 2,
              y: np.ndarray | None = None):
    """Forward-chaining folds over the (time-sorted) dev windows: train on the past only.

    Blocks are contiguous in time. With labels `y`, block edges are placed so every block holds
    about the same number of positive windows (failures are bursty; equal-length blocks can end
    up with none). Without `y`, blocks have equal length."""
    dev_idx = np.sort(dev_idx)
    if y is not None and y[dev_idx].sum() >= n_blocks:
        cum = np.cumsum(y[dev_idx])
        edges = [int(np.searchsorted(cum, cum[-1] * k / n_blocks, side="right"))
                 for k in range(1, n_blocks)]
        blocks = np.split(dev_idx, edges)
    else:
        blocks = np.array_split(dev_idx, n_blocks)
    for k in range(first_val, n_blocks):
        va = blocks[k]
        tr = np.concatenate(blocks[:k])
        yield tr[tr < va[0] - gap], va


def signal_free_positives(ds: dict) -> np.ndarray:
    """Positive windows whose upcoming failure is caused by a fault that starts AFTER the window
    ends: no input feature can carry a warning, so they are left out of the training loss."""
    y, failing, ep_idx = ds["y"].astype(bool), ds["failing"].astype(bool), ds["ep_idx"]
    times, H, W = ds["times"], int(ds["config"]["horizon"]), int(ds["config"]["window_s"])
    starts = [e["start"] for e in ds["episodes"]]
    out = np.zeros(len(y), dtype=bool)
    for t in np.flatnonzero(y):
        nxt = np.flatnonzero(failing[t + 1:t + 1 + H])
        if len(nxt) == 0:
            continue
        k = ep_idx[t + 1 + nxt[0]]
        if k >= 0 and times[t] + W <= starts[k]:
            out[t] = True
    return out


def choose_epochs(curves: list[list[float]]) -> tuple[int, list[float]]:
    """Epoch count (1-based) maximising the mean fold PR-AUC, after a 3-epoch moving average."""
    mean = np.nanmean(np.array(curves, dtype=float), axis=0)
    smooth = np.convolve(np.pad(mean, 1, mode="edge"), np.ones(3) / 3, mode="valid")
    return int(np.nanargmax(smooth)) + 1, mean.tolist()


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


def finetune(model: nn.Module, Xtr, ytr, epochs: int, seed: int, lr: float = 3e-3,
             log=print, ttf_tr: np.ndarray | None = None, ttf_weight: float = 0.3,
             evals: dict | None = None, noise: float = 0.05, token_drop: float = 0.1,
             weight_decay: float = 1e-3, batch_size: int = 32) -> dict:
    """Supervised training for a FIXED number of epochs with class-balanced BCE.

    Augmentation (training only): small Gaussian noise on the scaled features and random
    (time, service) token dropout to 0 (= the training median). If `evals` is given
    ({name: (X, y)}), PR-AUC and predictions are recorded after every epoch."""
    from sklearn.metrics import average_precision_score

    rng = np.random.default_rng(seed)
    gen = torch.Generator().manual_seed(seed)
    pos = max(float(ytr.sum()), 1.0)
    lossf = nn.BCEWithLogitsLoss(pos_weight=torch.tensor((len(ytr) - pos) / pos))
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
    curves = {k: [] for k in (evals or {})}
    preds = {k: [] for k in (evals or {})}
    for _ in range(epochs):
        model.train()
        for b in batches(len(Xtr), batch_size, rng):
            x, y = torch.from_numpy(Xtr[b]), torch.from_numpy(ytr[b].astype(np.float32))
            if noise:
                x = x + noise * torch.randn(x.shape, generator=gen)
            if token_drop:
                x = x * (torch.rand(x.shape[:3], generator=gen) >= token_drop).unsqueeze(-1)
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
        for k, (Xe, ye) in (evals or {}).items():
            pe = predict(model, Xe)
            preds[k].append(pe)
            curves[k].append(float(average_precision_score(ye, pe))
                             if 0 < ye.sum() < len(ye) else float("nan"))
    return {"curves": curves, "preds": preds}


# ---------------------------------------------------------------- one experiment
def run_one(name: str, ds: dict, seed: int, epochs: int, pre_epochs: int, log=print):
    """`epochs` = maximum fine-tuning epochs tried in cross-validation."""
    torch.manual_seed(seed)
    np.random.seed(seed)
    cfg = ds["config"]
    L, H = cfg["lookback"], cfg["horizon"]
    X, y, masks = ds["X"], ds["y"].astype(np.int64), ds["masks"]
    T = len(y)
    idx_all = scorable_index(ds["present"], L)
    score = np.full(T, -np.inf)
    ttf_pred = np.full(T, np.nan)
    ttf_true = time_to_failure(ds["failing"], cfg["window_s"], TTF_MAX_WINDOWS)
    dev = np.flatnonzero(masks["train"] | masks["val"])
    folds = list(dev_folds(dev, gap=L + H, y=y))
    oof_idx = np.concatenate([va for _, va in folds])
    oof_mask = np.zeros(T, dtype=bool)
    oof_mask[oof_idx] = True
    val_score = None  # OOF scores for neural models; the normal scores otherwise
    info: dict = {"protocol": "forward-chaining CV on train+val, OOF threshold"}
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
        N, F = X.shape[1], X.shape[2]
        keep = ~signal_free_positives(ds)
        info["signal_free_dropped"] = int((~keep[dev]).sum())
        is_tf = name.startswith("transformer")

        def build() -> nn.Module:
            if name in ("lstm", "gru"):
                return RNNClassifier(N, F, cell=name)
            return CallGraphTransformer(N, F, L, torch.from_numpy(ds["adj"]),
                                        use_graph=(name != "transformer_nograph"))

        def fit(idx, n_epochs, evals=None):
            model = build()
            if state0 is not None:
                model.load_state_dict(state0)
            idx = idx[keep[idx]]
            out = finetune(model, make_windows(X, idx, L), y[idx], n_epochs, seed, log=log,
                           ttf_tr=ttf_true[idx] if is_tf else None, evals=evals)
            return model, out

        state0 = None
        if name in ("transformer", "transformer_nograph"):
            # self-supervised pre-training on every scorable window of the dev period
            dev_end = ds["split_ranges"]["train"] | ds["split_ranges"]["val"]
            pre_idx = idx_all[dev_end[idx_all]]
            info["pretrain_windows"] = int(len(pre_idx))
            model = build()
            info["pretrain_loss"] = pretrain(model, make_windows(X, pre_idx, L), pre_epochs,
                                             seed, log=log)
            state0 = {k: v.clone() for k, v in model.state_dict().items()}

        curves, fold_preds = [], []
        for k, (tr, va) in enumerate(folds):
            _, out = fit(tr, epochs, {"va": (make_windows(X, va, L), y[va])})
            curves.append(out["curves"]["va"])
            fold_preds.append(out["preds"]["va"])
            best_ap = max((c for c in out["curves"]["va"] if c == c), default=float("nan"))
            log(f"  fold {k}: train={len(tr)} val={len(va)} pos={int(y[va].sum())} "
                f"best_ap={best_ap:.3f}")
        best_ep, mean_curve = choose_epochs(curves)
        val_score = np.full(T, -np.inf)
        for (_, va), pr in zip(folds, fold_preds, strict=True):
            val_score[va] = pr[best_ep - 1]
        info |= {"cv_mean_pr_auc_curve": mean_curve, "epochs_chosen": best_ep}
        log(f"  {name}: chosen epochs={best_ep} (cv mean ap={mean_curve[best_ep - 1]:.3f})")

        model, _ = fit(dev, best_ep)
        info["params"] = n_params(model)
        Xall = make_windows(X, idx_all, L)
        score[idx_all] = predict(model, Xall)
        if is_tf:
            ttf_pred[idx_all] = predict_ttf(model, Xall)
        model.eval()
        with torch.no_grad():
            info |= latency_ms(lambda xb: model(xb), torch.from_numpy(Xall[:1]))
        info["model"] = model

    info["train_seconds"] = time.time() - t0
    if val_score is None:
        val_score = score
    thr = choose_threshold(y[oof_mask], val_score[oof_mask])
    results = {"model": name, "seed": seed, "threshold": thr}
    naive_ttf = float(np.nanmedian(ttf_true[masks["train"]])) \
        if np.isfinite(ttf_true[masks["train"]]).any() else None
    targets = [e["target"] for e in ds["episodes"]]
    no_ttf = np.full(T, np.nan)
    for split in EVAL_SPLITS:
        m = oof_mask if split == "val" else masks[split]
        sc = val_score if split == "val" else score
        tp = no_ttf if split == "val" else ttf_pred
        if m.sum() == 0:
            continue
        results[split] = window_metrics(y[m], sc[m], thr) | event_metrics(
            sc, ds["failing"], m, thr, H, cfg["window_s"]) | root_cause_metrics(
            sc, ds["failing"], m, thr, H, X, ds["ep_idx"], targets,
            list(ds["services"])) | ttf_metrics(tp, ttf_true, m, naive_ttf)
    return results, score, info


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console
    p = argparse.ArgumentParser()
    p.add_argument("--run", default="full")
    p.add_argument("--models", nargs="+", default=["all"])
    p.add_argument("--seeds", nargs="+", type=int, default=[0])
    p.add_argument("--epochs", type=int, default=40, help="max fine-tune epochs tried in CV")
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
