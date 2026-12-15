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


def event_metrics(score: np.ndarray, failing: np.ndarray, valid: np.ndarray, threshold: float,
                  horizon: int, window_s: int) -> dict:
    """Incident-level early-warning metrics on a contiguous time series.

    score/failing/valid are aligned per window. `valid` marks windows that belong to this split
    (masked windows never raise alerts and are not counted as monitored time).
    """
    alert = (score >= threshold) & valid & ~failing.astype(bool)
    starts = [s for s in incident_starts(failing) if valid[max(0, s - horizon):s].any()]
    warned, leads = 0, []
    for s in starts:
        lo = max(0, s - horizon)
        hits = np.flatnonzero(alert[lo:s])
        if len(hits):
            warned += 1
            leads.append((s - (lo + hits[0])) * window_s)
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
