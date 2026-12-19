"""Non-neural baselines. Each returns one anomaly/failure score per window (higher = worse)."""

from __future__ import annotations

import numpy as np

from traceguard.data.dataset import FEATURES, SERVICES

LATENCY_ERR = [FEATURES.index(f) for f in ("srv_p95", "srv_err", "in_p95", "in_err")]


def slo_proximity_score(X_raw: np.ndarray, slo: dict) -> np.ndarray:
    """Rule 1: how close the frontend is to its SLO right now (1.0 = at the limit).

    This is what a typical static alert does: page when p99 latency or error rate gets near
    the SLO, or when traffic drops."""
    fe = SERVICES.index("frontend")
    p99 = X_raw[:, fe, FEATURES.index("srv_p99")] / slo["p99_ms"]
    err = X_raw[:, fe, FEATURES.index("srv_err")] / slo["error_rate"]
    cnt = X_raw[:, fe, FEATURES.index("srv_count")]
    drop = slo["min_count"] / np.maximum(cnt, 1e-3)
    return np.maximum.reduce([p99, err, drop])


def max_zscore_score(X: np.ndarray) -> np.ndarray:
    """Rule 2: largest normalized latency/error value of any service right now.

    X is already robust-scaled on training data, so this is a 'z-score > k on any service'
    alert, the usual static per-service threshold."""
    return X[:, :, LATENCY_ERR].max(axis=(1, 2))


def window_features(X: np.ndarray, t_idx: np.ndarray, k: int = 3) -> np.ndarray:
    """Flatten the last k windows (and the change over them) for classic models."""
    cur = np.stack([X[t_idx - j] for j in range(k)], axis=1)  # [n, k, N, F]
    delta = cur[:, 0] - cur[:, -1]
    return np.concatenate([cur.reshape(len(t_idx), -1), delta.reshape(len(t_idx), -1)], axis=1)


class IForestModel:
    """Isolation Forest fit on normal training windows only (unsupervised anomaly detector)."""

    def __init__(self, seed: int = 0, k: int = 3):
        # imported here so the serving path (slo_proximity_score) does not load scikit-learn
        from sklearn.ensemble import IsolationForest

        self.k = k
        self.model = IsolationForest(n_estimators=300, contamination="auto", random_state=seed,
                                     n_jobs=-1)

    def fit(self, X: np.ndarray, normal_idx: np.ndarray) -> IForestModel:
        self.model.fit(window_features(X, normal_idx, self.k))
        return self

    def score(self, X: np.ndarray, t_idx: np.ndarray) -> np.ndarray:
        return -self.model.score_samples(window_features(X, t_idx, self.k))
