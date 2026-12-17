"""Which service is most likely behind a predicted failure? (a simple, explainable heuristic)

The frontend's latency rises whenever *anything* downstream is slow, so it is a poor suspect.
We rank the downstream services by how abnormal their latency/error looks (robust z-score,
from the caller-side `in_*` view and the service's own `srv_*` spans) and blame the worst one.
Only if no downstream service is clearly abnormal (z < 3) do we blame the frontend itself.

Used by evaluation ("downstream risk accuracy" against the fault log) and by the live API's
mitigation suggestion, so both always agree.
"""

from __future__ import annotations

import numpy as np

from traceguard.data.dataset import FEATURES, SERVICES

SIGNALS = [FEATURES.index(f) for f in ("srv_p95", "in_p95", "srv_err", "in_err")]
FRONTEND = SERVICES.index("frontend")


def service_risk(x_norm_last: np.ndarray) -> np.ndarray:
    """Per-service abnormality score [N] = max robust z over latency/error signals (>= 0)."""
    return np.maximum(x_norm_last[:, SIGNALS].max(axis=1), 0.0)


def suspect_service(x_norm_last: np.ndarray, min_z: float = 3.0) -> int:
    """Index of the suspected root-cause service for one window [N, F] of normalized features."""
    risk = service_risk(x_norm_last)
    downstream = risk.copy()
    downstream[FRONTEND] = -np.inf
    best = int(np.argmax(downstream))
    return best if downstream[best] >= min_z else FRONTEND


def rank_suspects(x_norm_last: np.ndarray, k: int = 3, min_z: float = 3.0) -> list[dict]:
    """Top-k suspected services with scores, in blame order.

    Same rule as suspect_service: downstream services ranked by abnormality first; the frontend
    comes first only when no downstream service reaches min_z. So rank[0] == suspect_service."""
    risk = service_risk(x_norm_last)
    order = [int(i) for i in np.argsort(-risk, kind="stable") if i != FRONTEND]
    if risk[order[0]] >= min_z:
        order.append(FRONTEND)
    else:
        order.insert(0, FRONTEND)
    out = []
    for i in order[:k]:
        j = SIGNALS[int(np.argmax(x_norm_last[i, SIGNALS]))]
        out.append({"service": SERVICES[i], "score": round(float(risk[i]), 2),
                    "signal": FEATURES[j]})
    return out


def top_signals(x_norm_last: np.ndarray, k: int = 3) -> list[dict]:
    """The k most abnormal (service, latency/error signal) pairs, by robust z."""
    sub = x_norm_last[:, SIGNALS]
    flat = np.argsort(-sub, axis=None, kind="stable")[:k]
    out = []
    for f in flat:
        i, j = divmod(int(f), len(SIGNALS))
        out.append({"service": SERVICES[i], "signal": FEATURES[SIGNALS[j]],
                    "z": round(float(sub[i, j]), 2)})
    return out
