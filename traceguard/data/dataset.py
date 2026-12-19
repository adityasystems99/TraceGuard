"""Build the labeled dataset from collected windows and the fault log.

Pipeline:
  long-format window rows ──> tensor X[time, service, feature] on a contiguous time grid
  frontend SLO check      ──> failing[t]  (the user-facing service is breaking right now)
  look-ahead              ──> y[t] = 1 if an incident is ongoing in (t, t+horizon]
  time splits with gaps   ──> train / val / test, with the unseen fault types held out

Usage:
  python -m traceguard.data.dataset --run short
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

SERVICES = ["frontend", "productcatalogservice", "currencyservice", "cartservice",
            "recommendationservice", "checkoutservice", "shippingservice", "paymentservice",
            "emailservice", "adservice"]
# srv_* from the service's own SERVER spans; in_* = calls into it seen by callers;
# out_* = calls it makes to others.
FEATURES = ["srv_count", "srv_err", "srv_p50", "srv_p95", "srv_p99",
            "in_count", "in_err", "in_p50", "in_p95",
            "out_count", "out_err", "out_p95"]
COUNT_FEATURES = {"srv_count", "in_count", "out_count"}
LATENCY_FEATURES = {"srv_p50", "srv_p95", "srv_p99", "in_p50", "in_p95", "out_p95"}


@dataclass
class DatasetConfig:
    window_s: int = 10
    lookback: int = 18            # input length L (3 minutes)
    horizon: int = 6              # predict failure within the next H windows (1 minute)
    min_incident_windows: int = 2  # a breach must last >= 20 s to count as an incident
    recovery_s: int = 180         # windows this long after a fault ends still belong to it
    split_fractions: tuple = (0.50, 0.20, 0.30)  # train / val / test, by time (see DECISIONS)
    # SLO thresholds; None = derived from normal training windows (see derive_slo)
    slo_p99_ms: float | None = None
    slo_error_rate: float = 0.05
    slo_min_traffic_ratio: float = 0.4
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------- tensor building
def load_windows(run_dir: Path) -> pd.DataFrame:
    return pd.read_parquet(run_dir / "windows")


def build_tensor(df: pd.DataFrame, window_s: int = 10):
    """Return (times[T], X[T,N,F] raw values, present[T], edge_counts[N,N])."""
    t0, t1 = int(df.window_start.min()), int(df.window_start.max())
    times = np.arange(t0, t1 + window_s, window_s)
    tindex = {t: i for i, t in enumerate(times)}
    sindex = {s: i for i, s in enumerate(SERVICES)}
    T, N, F = len(times), len(SERVICES), len(FEATURES)
    X = np.zeros((T, N, F), dtype=np.float32)
    present = np.zeros(T, dtype=bool)
    present[[tindex[t] for t in df.window_start.unique()]] = True
    fi = {f: i for i, f in enumerate(FEATURES)}

    svc = df[(df.kind == "svc") & df.name.isin(SERVICES)]
    if not svc.empty:  # empty: only unknown services in these windows (indices would be float)
        ti = svc.window_start.map(tindex).to_numpy()
        si = svc.name.map(sindex).to_numpy()
        for col, feat in (("count", "srv_count"), ("error_rate", "srv_err"),
                          ("p50_ms", "srv_p50"), ("p95_ms", "srv_p95"), ("p99_ms", "srv_p99")):
            X[ti, si, fi[feat]] = svc[col].to_numpy()

    edges = df[df.kind == "edge"].copy()
    # reindex: a split of zero edge rows (or names without "->") has fewer than two columns
    parts = edges.name.str.split("->", expand=True).reindex(columns=[0, 1])
    edges["src"], edges["dst"] = parts[0], parts[1]
    edges = edges[edges.src.isin(SERVICES) & edges.dst.isin(SERVICES)]
    edge_counts = np.zeros((N, N), dtype=np.float64)
    for (src, dst), g in edges.groupby(["src", "dst"]):
        edge_counts[sindex[src], sindex[dst]] = g["count"].sum()

    for key, prefix in (("dst", "in"), ("src", "out")):
        if edges.empty:  # no calls between known services in these windows
            break
        g = edges.assign(err_n=edges["errors"], w_p50=edges["p50_ms"] * edges["count"])
        agg = g.groupby(["window_start", key]).agg(
            count=("count", "sum"), err_n=("err_n", "sum"), w_p50=("w_p50", "sum"),
            p95=("p95_ms", "max")).reset_index()
        ti = agg.window_start.map(tindex).to_numpy()
        si = agg[key].map(sindex).to_numpy()
        cnt = agg["count"].to_numpy()
        safe = np.maximum(cnt, 1)
        X[ti, si, fi[f"{prefix}_count"]] = cnt
        X[ti, si, fi[f"{prefix}_err"]] = agg["err_n"].to_numpy() / safe
        X[ti, si, fi[f"{prefix}_p95"]] = agg["p95"].to_numpy()
        if prefix == "in":
            X[ti, si, fi["in_p50"]] = agg["w_p50"].to_numpy() / safe
    return times, X, present, edge_counts


def adjacency_from_edges(edge_counts: np.ndarray, min_calls: float = 1.0) -> np.ndarray:
    """Directed call graph A[i, j] = 1 if service i calls service j."""
    return (edge_counts >= min_calls).astype(np.float32)


# ---------------------------------------------------------------- faults
def load_fault_log(path: Path) -> list[dict]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def episodes_from_log(events: list[dict]) -> list[dict]:
    return [e for e in events if e["event"] == "episode_end"]


def annotate_faults(times: np.ndarray, episodes: list[dict], recovery_s: int, window_s: int):
    """Per window: index of the fault episode it belongs to (-1 = none) and its fault type."""
    ep_idx = np.full(len(times), -1, dtype=np.int32)
    ftype = np.array([""] * len(times), dtype=object)
    for k, e in enumerate(episodes):
        m = (times + window_s > e["start"]) & (times < e["end"] + recovery_s)
        ep_idx[m] = k
        ftype[m] = e["fault"]
    return ep_idx, ftype


# ---------------------------------------------------------------- labels
def derive_slo(X: np.ndarray, normal: np.ndarray, cfg: DatasetConfig) -> dict:
    """SLO thresholds from normal (fault-free, training-period) frontend behaviour.

    Latency SLO = the larger of 3x the median normal p99 and 1.5x the 99.9th percentile of
    normal p99, rounded up to 50 ms. So normal noise almost never counts as a failure.
    """
    fe = SERVICES.index("frontend")
    p99 = X[normal, fe, FEATURES.index("srv_p99")]
    cnt = X[normal, fe, FEATURES.index("srv_count")]
    if cfg.slo_p99_ms is not None:
        lat = cfg.slo_p99_ms
    else:
        lat = max(3 * np.median(p99), 1.5 * np.quantile(p99, 0.999))
        lat = float(np.ceil(lat / 50) * 50)
    return {"p99_ms": lat, "error_rate": cfg.slo_error_rate,
            "min_count": float(cfg.slo_min_traffic_ratio * np.median(cnt)),
            "normal_median_p99_ms": float(np.median(p99)),
            "normal_median_count": float(np.median(cnt))}


def breach(X: np.ndarray, slo: dict) -> np.ndarray:
    """Raw per-window SLO breach on the frontend: p99 too slow, erroring, or traffic collapsed.

    The traffic rule matters when the frontend itself is down: it then emits no spans at all,
    so p99 and error rate alone would wrongly look healthy."""
    fe = SERVICES.index("frontend")
    p99 = X[:, fe, FEATURES.index("srv_p99")]
    err = X[:, fe, FEATURES.index("srv_err")]
    cnt = X[:, fe, FEATURES.index("srv_count")]
    return (p99 > slo["p99_ms"]) | (err > slo["error_rate"]) | (cnt < slo["min_count"])


def incidents_from_breach(raw: np.ndarray, min_len: int) -> np.ndarray:
    """Keep only breach runs at least `min_len` windows long."""
    out = np.zeros_like(raw, dtype=bool)
    t = 0
    while t < len(raw):
        if raw[t]:
            e = t
            while e < len(raw) and raw[e]:
                e += 1
            if e - t >= min_len:
                out[t:e] = True
            t = e
        else:
            t += 1
    return out


def make_labels(failing: np.ndarray, horizon: int) -> np.ndarray:
    """y[t] = 1 if any window in (t, t+horizon] is failing."""
    T = len(failing)
    y = np.zeros(T, dtype=np.int8)
    for h in range(1, horizon + 1):
        y[: T - h] |= failing[h:].astype(np.int8)
    return y


# ---------------------------------------------------------------- splits
def time_splits(T: int, fractions: tuple, gap: int) -> dict[str, np.ndarray]:
    """Contiguous train | gap | val | gap | test masks. The gap stops input windows of one
    split from overlapping the labels of another."""
    a = int(T * fractions[0])
    b = int(T * (fractions[0] + fractions[1]))
    idx = np.arange(T)
    return {"train": idx < a - gap, "val": (idx >= a) & (idx < b - gap), "test": idx >= b}


def touches(ep_idx: np.ndarray, ftype: np.ndarray, types: set[str], lookback: int,
            horizon: int) -> np.ndarray:
    """True for windows whose input (t-L, t] or label range (t, t+H] overlaps a fault of `types`."""
    hit = np.isin(ftype, list(types)).astype(np.int32)
    T = len(hit)
    out = np.zeros(T, dtype=bool)
    for d in range(-lookback + 1, horizon + 1):
        lo, hi = max(0, -d), min(T, T - d)
        out[lo:hi] |= hit[lo + d: hi + d].astype(bool)
    return out


def sample_mask(present: np.ndarray, failing: np.ndarray, lookback: int, horizon: int):
    """Windows usable as a prediction point: full input history and label range observed,
    and not already failing (that would be detection, not prediction)."""
    T = len(present)
    ok = np.zeros(T, dtype=bool)
    csum = np.concatenate([[0], np.cumsum(present)])
    for t in range(lookback - 1, T - horizon):
        if csum[t + horizon + 1] - csum[t - lookback + 1] == lookback + horizon:
            ok[t] = True
    return ok & ~failing


# ---------------------------------------------------------------- normalization
def transform(X: np.ndarray) -> np.ndarray:
    """log1p on counts and latencies (they are heavy-tailed); rates stay as they are."""
    Z = X.copy()
    for i, f in enumerate(FEATURES):
        if f in COUNT_FEATURES or f in LATENCY_FEATURES:
            Z[..., i] = np.log1p(np.maximum(Z[..., i], 0))
    return Z


def fit_scaler(Z: np.ndarray, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Robust per-(service, feature) center/scale from training windows."""
    ref = Z[mask]
    med = np.median(ref, axis=0)
    iqr = np.quantile(ref, 0.75, axis=0) - np.quantile(ref, 0.25, axis=0)
    std = ref.std(axis=0)
    scale = np.where(iqr > 1e-6, iqr, np.where(std > 1e-6, std, 1.0))
    return med.astype(np.float32), scale.astype(np.float32)


def apply_scaler(Z: np.ndarray, med: np.ndarray, scale: np.ndarray) -> np.ndarray:
    return np.clip((Z - med) / scale, -10, 10).astype(np.float32)


# ---------------------------------------------------------------- main build
def mask_suspends(times: np.ndarray, present: np.ndarray, suspends: list[dict],
                  settle_s: float = 60.0) -> np.ndarray:
    """Mark windows during a laptop suspend (plus settle_s after resume) as missing.
    While the machine sleeps the cluster sleeps too: the empty windows would otherwise
    look like a traffic collapse and become fake incidents."""
    present = present.copy()
    for s in suspends:
        lo, hi = s["at"] - 10, s["at"] + s["lost_s"] + settle_s  # "at" = sleep began
        present[(times >= lo) & (times <= hi)] = False
    return present


def build(run_dir: Path, cfg: DatasetConfig, seen: list[str], unseen: list[str],
          suspends: list[dict] | None = None) -> dict:
    df = load_windows(run_dir)
    times, X, present, edge_counts = build_tensor(df, cfg.window_s)
    present = mask_suspends(times, present, suspends or [])
    episodes = episodes_from_log(load_fault_log(run_dir / "faults.jsonl"))
    ep_idx, ftype = annotate_faults(times, episodes, cfg.recovery_s, cfg.window_s)
    T = len(times)
    splits = time_splits(T, cfg.split_fractions, gap=cfg.lookback + cfg.horizon)

    normal_train = splits["train"] & present & (ep_idx < 0)
    slo = derive_slo(X, normal_train, cfg)
    raw_breach = breach(X, slo) & present
    failing = incidents_from_breach(raw_breach, cfg.min_incident_windows)
    y = make_labels(failing, cfg.horizon)
    usable = sample_mask(present, failing, cfg.lookback, cfg.horizon)

    touch_unseen = touches(ep_idx, ftype, set(unseen), cfg.lookback, cfg.horizon)
    touch_seen = touches(ep_idx, ftype, set(seen), cfg.lookback, cfg.horizon)
    masks = {
        "train": splits["train"] & usable & ~touch_unseen,
        "val": splits["val"] & usable & ~touch_unseen,
        "test": splits["test"] & usable & ~touch_unseen,           # seen fault types only
        "test_unseen": splits["test"] & usable & ~touch_seen,      # unseen fault types only
    }
    # Train-period edges define the call graph (never peek at test traffic).
    train_rows = df[df.window_start <= times[splits["train"]].max()]
    _, _, _, train_edges = build_tensor(train_rows, cfg.window_s)
    adj = adjacency_from_edges(train_edges)

    Z = transform(X)
    med, scale = fit_scaler(Z, splits["train"] & present)
    Xn = apply_scaler(Z, med, scale)
    return {"times": times, "X_raw": X, "X": Xn, "present": present, "failing": failing,
            "raw_breach": raw_breach, "y": y, "ep_idx": ep_idx, "ftype": ftype.astype(str),
            "adj": adj, "scaler_med": med, "scaler_scale": scale, "masks": masks,
            "split_ranges": {k: v for k, v in splits.items()}, "slo": slo,
            "episodes": episodes, "config": asdict(cfg), "seen": seen, "unseen": unseen}


def save(ds: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    arrays = {k: ds[k] for k in ("times", "X_raw", "X", "present", "failing", "raw_breach", "y",
                                 "ep_idx", "ftype", "adj", "scaler_med", "scaler_scale")}
    arrays |= {f"mask_{k}": v for k, v in ds["masks"].items()}
    arrays |= {f"range_{k}": v for k, v in ds["split_ranges"].items()}
    np.savez_compressed(out / "dataset.npz", **arrays)
    meta = {"slo": ds["slo"], "config": ds["config"], "seen": ds["seen"], "unseen": ds["unseen"],
            "services": SERVICES, "features": FEATURES, "episodes": ds["episodes"]}
    (out / "dataset_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def load(out: Path) -> dict:
    z = np.load(out / "dataset.npz", allow_pickle=False)
    ds = {k: z[k] for k in z.files if not k.startswith(("mask_", "range_"))}
    ds["masks"] = {k[5:]: z[k] for k in z.files if k.startswith("mask_")}
    ds["split_ranges"] = {k[6:]: z[k] for k in z.files if k.startswith("range_")}
    ds |= json.loads((out / "dataset_meta.json").read_text(encoding="utf-8"))
    return ds


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows console
    p = argparse.ArgumentParser()
    p.add_argument("--run", default="full")
    p.add_argument("--horizon", type=int, default=DatasetConfig.horizon)
    p.add_argument("--slo-p99-ms", type=float, default=None)
    p.add_argument("--lookback", type=int, default=DatasetConfig.lookback)
    p.add_argument("--splits", type=float, nargs=3, default=None,
                   help="train/val/test time fractions (default 0.50 0.20 0.30)")
    a = p.parse_args()
    run_dir = Path("data") / a.run
    meta_path = run_dir / "meta.json"
    meta = (json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists()
            else {"seen": [], "unseen": []})
    cfg = DatasetConfig(horizon=a.horizon, slo_p99_ms=a.slo_p99_ms, lookback=a.lookback)
    if a.splits:
        cfg.split_fractions = tuple(a.splits)
    ds = build(run_dir, cfg, meta["seen"], meta["unseen"], meta.get("suspends"))
    save(ds, run_dir)
    print("SLO:", ds["slo"])
    for k, m in ds["masks"].items():
        print(f"{k:12s} samples={int(m.sum()):6d} positives={int(ds['y'][m].sum()):5d}")


if __name__ == "__main__":
    main()
