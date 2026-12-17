"""Which service is most likely behind a predicted failure? (a simple, explainable heuristic)

The frontend's latency rises whenever *anything* downstream is slow, so it is a poor suspect.
We rank the downstream services by how abnormal their latency/error looks (robust z-score,
from the caller-side `in_*` view and the service's own `srv_*` spans) and blame the worst one.
Only if no downstream service is clearly abnormal (z < 3) do we blame the frontend itself.

Two rules live here. The plain z-score rule (suspect_service / rank_suspects) is what
evaluation.py's "downstream risk accuracy" in RESULTS.md measures. The call-path rule
(rank_suspects_path) was chosen for the live API and the agent because it ranked better on the
dev period (train+val) only: see scripts/eval_rootcause_rules.py and
results/full/rootcause_rules.json. The live mitigation hint names the top suspect of the rule
in use, so the two always agree.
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


def rank_suspects(x_norm_last: np.ndarray, k: int = 3, min_z: float = 3.0,
                  adj: np.ndarray | None = None) -> list[dict]:
    """Top-k suspected services with scores, in blame order.

    Default rule (adj=None), same as suspect_service: downstream services by abnormality; the
    frontend comes first only when no downstream service reaches min_z.
    Graph rule (adj = caller->callee matrix): an abnormal service whose own callee is also
    abnormal is probably just waiting on that callee, so it moves behind the abnormal services
    whose callees all look normal ("blame the deepest abnormal service on the call path")."""
    risk = service_risk(x_norm_last)
    order = [int(i) for i in np.argsort(-risk, kind="stable") if i != FRONTEND]
    if adj is not None:
        abnormal = risk >= min_z
        explained = {i for i in order if abnormal[i] and (abnormal & (adj[i] > 0)).any()}
        order = ([i for i in order if abnormal[i] and i not in explained]
                 + [i for i in order if i in explained]
                 + [i for i in order if not abnormal[i]])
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


OWN = [FEATURES.index(f) for f in ("srv_p95", "srv_err")]
SEEN = [FEATURES.index(f) for f in ("in_p95", "in_err")]


def rank_suspects_path(x_norm_last: np.ndarray, adj: np.ndarray, k: int = 3,
                       explain_z: float = 2.0, min_z: float = 3.0) -> list[dict]:
    """Call-path rule: follow the blame down the call graph, and catch a slow caller.

    1. Common caller: when >= 2 callees of one (non-frontend) caller look slow from the callers'
       side (in_* z >= min_z) while their own server spans look normal (srv_* z < explain_z),
       the slowness is on the caller's side (e.g. its network), so the caller is blamed first.
    2. Chain: a service whose callee is elevated (z >= explain_z) is probably waiting on it;
       blame passes to that callee, repeatedly (deepest elevated service on the path).
       Downstream services are taken in order of abnormality, each preceded by its chain end.
    3. The frontend itself comes first only if nothing downstream is elevated, else last."""
    risk = service_risk(x_norm_last)
    own = x_norm_last[:, OWN].max(axis=1)
    seen = x_norm_last[:, SEEN].max(axis=1)
    n = len(risk)
    callers = []
    for c in range(n):
        if c == FRONTEND:
            continue
        kids = [j for j in range(n) if adj[c, j] > 0 and seen[j] >= min_z and own[j] < explain_z]
        if len(kids) >= 2:
            callers.append((float(np.mean(risk[kids])), c))

    def blame(i: int, depth: int = 0) -> int:
        kids = [j for j in range(n) if adj[i, j] > 0 and risk[j] >= explain_z]
        if not kids or depth > n:
            return i
        return blame(max(kids, key=lambda j: risk[j]), depth + 1)

    order: list[int] = [c for _, c in sorted(callers, reverse=True)]
    downstream = [int(i) for i in np.argsort(-risk, kind="stable") if i != FRONTEND]
    if not callers and risk[downstream[0]] < explain_z:
        order.append(FRONTEND)  # nothing elevated downstream
    for i in downstream:
        for j in (blame(i), i):
            if j != FRONTEND and j not in order:
                order.append(j)
    if FRONTEND not in order:
        order.append(FRONTEND)
    out = []
    for i in order[:k]:
        sig = SIGNALS[int(np.argmax(x_norm_last[i, SIGNALS]))]
        out.append({"service": SERVICES[i], "score": round(float(risk[i]), 2),
                    "signal": FEATURES[sig]})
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
