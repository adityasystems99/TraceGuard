"""Evaluation metrics shared by every model, so all of them are scored the same way.

Window level (only on windows that are not already failing):
  PR-AUC, ROC-AUC, and precision/recall/F1 at a threshold chosen on the validation split.
Incident level:
  an incident is a run of consecutive failing windows. It is "warned" if an alert fired in
  the `horizon` windows just before it started. Lead time = incident start - first alert.
False alarms:
  an alert onset (score crosses the threshold) with no incident starting within `horizon`
  windows, counted per hour of monitored time.
"""

from __future__ import annotations

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score


def incident_starts(failing: np.ndarray) -> np.ndarray:
    """Indices where a run of failing windows begins."""
    f = failing.astype(bool)
    prev = np.concatenate([[False], f[:-1]])
    return np.flatnonzero(f & ~prev)


def choose_threshold(y: np.ndarray, score: np.ndarray) -> float:
    """Threshold that maximizes F1 on (validation) data."""
    if y.sum() == 0:
        return float(np.quantile(score, 0.99))
    best_t, best_f1 = 0.5, -1.0
    for t in np.unique(np.quantile(score, np.linspace(0.5, 0.999, 200))):
        pred = score >= t
        tp = (pred & (y == 1)).sum()
        if tp == 0:
            continue
        prec, rec = tp / pred.sum(), tp / y.sum()
        f1 = 2 * prec * rec / (prec + rec)
        if f1 > best_f1:
            best_t, best_f1 = float(t), f1
    return best_t


def window_metrics(y: np.ndarray, score: np.ndarray, threshold: float) -> dict:
    out: dict = {"n": int(len(y)), "positives": int(y.sum())}
    if 0 < y.sum() < len(y):
        out["pr_auc"] = float(average_precision_score(y, score))
        out["roc_auc"] = float(roc_auc_score(y, score))
    else:
        out["pr_auc"] = out["roc_auc"] = None
    pred = score >= threshold
    tp = int((pred & (y == 1)).sum())
    fp = int((pred & (y == 0)).sum())
    fn = int((~pred & (y == 1)).sum())
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    out |= {"threshold": float(threshold), "precision": prec, "recall": rec,
            "f1": 2 * prec * rec / (prec + rec) if prec + rec else 0.0}
    return out


def incident_leads(score: np.ndarray, failing: np.ndarray, valid: np.ndarray, threshold: float,
                   horizon: int, window_s: int) -> list[int | None]:
    """Seconds of warning before each incident in the split (None = not warned in time)."""
    alert = (score >= threshold) & valid & ~failing.astype(bool)
    out: list[int | None] = []
    for s in incident_starts(failing):
        lo = max(0, s - horizon)
        if not valid[lo:s].any():
            continue
        hits = np.flatnonzero(alert[lo:s])
        out.append(int((s - (lo + hits[0])) * window_s) if len(hits) else None)
    return out


def event_metrics(score: np.ndarray, failing: np.ndarray, valid: np.ndarray, threshold: float,
                  horizon: int, window_s: int) -> dict:
    """Incident-level early-warning metrics on a contiguous time series.

    score/failing/valid are aligned per window. `valid` marks windows that belong to this split
    (masked windows never raise alerts and are not counted as monitored time).
    """
    alert = (score >= threshold) & valid & ~failing.astype(bool)
    starts = [s for s in incident_starts(failing) if valid[max(0, s - horizon):s].any()]
    per_incident = incident_leads(score, failing, valid, threshold, horizon, window_s)
    leads = [x for x in per_incident if x is not None]
    warned = len(leads)
    onsets = np.flatnonzero(alert & ~np.concatenate([[False], alert[:-1]]))
    start_set = np.asarray(starts)
    false_alarms = 0
    for t in onsets:
        if not ((start_set > t) & (start_set <= t + horizon)).any():
            false_alarms += 1
    hours = valid.sum() * window_s / 3600
    return {
        "incidents": len(starts),
        "incidents_warned": warned,
        "incident_recall": warned / len(starts) if starts else None,
        "median_lead_s": float(np.median(leads)) if leads else None,
        "mean_lead_s": float(np.mean(leads)) if leads else None,
        "alert_onsets": int(len(onsets)),
        "false_alarms": false_alarms,
        "false_alarms_per_hour": false_alarms / hours if hours else None,
        "monitored_hours": float(hours),
    }


def root_cause_metrics(score: np.ndarray, failing: np.ndarray, valid: np.ndarray,
                       threshold: float, horizon: int, X_norm: np.ndarray,
                       ep_idx: np.ndarray, targets: list[str], services: list[str]) -> dict:
    """'Downstream risk accuracy': for every incident the model warned about, is the suspected
    service at the first alert the service the fault was actually injected into?

    Only incidents caused by a logged fault count (there is no ground truth otherwise)."""
    from traceguard.rootcause import suspect_service

    alert = (score >= threshold) & valid & ~failing.astype(bool)
    hits, n = 0, 0
    for s in incident_starts(failing):
        lo = max(0, s - horizon)
        a = np.flatnonzero(alert[lo:s])
        k = ep_idx[s] if ep_idx[s] >= 0 else ep_idx[lo + a[0]] if len(a) else -1
        if not len(a) or k < 0 or not valid[max(0, s - horizon):s].any():
            continue
        n += 1
        hits += services[suspect_service(X_norm[lo + a[0]])] == targets[k]
    return {"root_cause_n": n, "root_cause_accuracy": hits / n if n else None,
            "root_cause_chance": 1 / len(services)}


def time_to_failure(failing: np.ndarray, window_s: int, max_windows: int) -> np.ndarray:
    """Seconds from window t until the next failing window, NaN if none within max_windows."""
    T = len(failing)
    out = np.full(T, np.nan)
    nxt = None
    for t in range(T - 1, -1, -1):
        if t + 1 < T and failing[t + 1]:
            nxt = t + 1
        if nxt is not None and nxt - t <= max_windows:
            out[t] = (nxt - t) * window_s
    return out


def ttf_metrics(pred_s: np.ndarray, true_s: np.ndarray, mask: np.ndarray,
                naive_s: float | None = None) -> dict:
    """Mean absolute error (s) of time-to-failure estimates, on windows where a failure follows."""
    m = mask & np.isfinite(true_s) & np.isfinite(pred_s)
    if m.sum() == 0:
        return {"ttf_n": 0, "ttf_mae_s": None, "ttf_naive_mae_s": None}
    out = {"ttf_n": int(m.sum()), "ttf_mae_s": float(np.abs(pred_s[m] - true_s[m]).mean())}
    out["ttf_naive_mae_s"] = (float(np.abs(naive_s - true_s[m]).mean())
                              if naive_s is not None else None)
    return out
