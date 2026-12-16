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
