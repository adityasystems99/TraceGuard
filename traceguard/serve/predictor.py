"""Live predictor: rolling window buffer + model. Pure Python (no web or Kafka code), so it is
easy to unit-test and to benchmark.

A *bundle* is everything inference needs, saved by `export_bundle`: model weights and
hyper-parameters, call graph, scaler, alert threshold and SLO.
"""

from __future__ import annotations

import time
from collections import deque
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from traceguard.collect.consumer import windows_to_rows
from traceguard.data.dataset import FEATURES, SERVICES, apply_scaler, build_tensor, transform
from traceguard.models.neural import CallGraphTransformer
from traceguard.rootcause import service_risk, suspect_service

FI = {f: i for i, f in enumerate(FEATURES)}


def export_bundle(path: Path, model: CallGraphTransformer, ds: dict, threshold: float,
                  name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "name": name, "state_dict": model.state_dict(), "threshold": float(threshold),
        "lookback": int(ds["config"]["lookback"]), "horizon": int(ds["config"]["horizon"]),
        "window_s": int(ds["config"]["window_s"]), "use_graph": model.use_graph,
        "adj": np.asarray(ds["adj"]), "scaler_med": np.asarray(ds["scaler_med"]),
        "scaler_scale": np.asarray(ds["scaler_scale"]), "slo": ds["slo"],
        "services": SERVICES, "features": FEATURES,
    }, path)


def window_to_row(window: dict) -> np.ndarray:
    """One aggregated window (from WindowAggregator) -> raw feature matrix [N, F]."""
    rows = windows_to_rows([window])
    if not rows:
        return np.zeros((len(SERVICES), len(FEATURES)), dtype=np.float32)
    _, X, _, _ = build_tensor(pd.DataFrame(rows))
    return X[0]


def suggest_mitigation(x_norm_last: np.ndarray, x_raw_last: np.ndarray, slo: dict) -> dict:
    """Name the most abnormal service and a *suggested* first action.

    This is a heuristic pointer for the on-call engineer, not an automatic remediation, and it
    has not been tested to prevent failures."""
    lat = [FI["srv_p95"], FI["in_p95"]]
    err = [FI["srv_err"], FI["in_err"]]
    lat_z = x_norm_last[:, lat].max(axis=1)
    err_z = x_norm_last[:, err].max(axis=1)
    fe = SERVICES.index("frontend")
    if x_raw_last[fe, FI["srv_count"]] < slo["min_count"]:
        return {"service": "frontend", "symptom": "traffic drop",
                "suggestion": "Check frontend pods/ingress (kubectl get pods -l app=frontend); "
                              "consider restarting or scaling the frontend."}
    i = suspect_service(x_norm_last)
    s = SERVICES[i]
    if err_z[i] > 3 and err_z[i] >= lat_z[i]:
        return {"service": s, "symptom": "error rate rising",
                "suggestion": f"Inspect {s} logs/recent changes; consider rollback or restart."}
    return {"service": s, "symptom": "latency rising",
            "suggestion": f"Check {s} CPU/network; consider scaling out {s} "
                          f"(kubectl scale deploy/{s} --replicas=2)."}


class Predictor:
    def __init__(self, bundle_path: Path):
        b = torch.load(bundle_path, map_location="cpu", weights_only=False)
        self.bundle = b
        self.lookback, self.threshold, self.slo = b["lookback"], b["threshold"], b["slo"]
        self.med, self.scale = b["scaler_med"], b["scaler_scale"]
        self.model = CallGraphTransformer(len(b["services"]), len(b["features"]), b["lookback"],
                                          torch.from_numpy(b["adj"]), use_graph=b["use_graph"])
        self.model.load_state_dict(b["state_dict"])
        self.model.eval()
        torch.set_num_threads(2)
        self.buffer: deque = deque(maxlen=self.lookback)  # (window_start, raw [N, F])
        self.latest: dict | None = None

    def predict_raw(self, raw_windows: np.ndarray) -> float:
        """raw_windows [L, N, F] of raw values -> failure probability."""
        return self.predict_both(raw_windows)[0]

    def predict_both(self, raw_windows: np.ndarray) -> tuple[float, float]:
        """-> (failure probability, estimated seconds to failure)."""
        x = apply_scaler(transform(raw_windows), self.med, self.scale)
        with torch.no_grad():
            logit, ttf_min = self.model.forward_both(torch.from_numpy(x[None]))
        return float(torch.sigmoid(logit).item()), max(float(ttf_min.item()) * 60.0, 0.0)

    def push(self, window: dict) -> dict | None:
        """Add a finished window; return a prediction once the buffer holds L windows."""
        self.buffer.append((window["window_start"], window_to_row(window)))
        if len(self.buffer) < self.lookback:
            return None
        raw = np.stack([r for _, r in self.buffer])
        t0 = time.perf_counter()
        prob, ttf_s = self.predict_both(raw)
        latency = time.perf_counter() - t0
        last_raw = raw[-1]
        last_norm = apply_scaler(transform(raw[-1:]), self.med, self.scale)[0]
        fe = SERVICES.index("frontend")
        p99 = float(last_raw[fe, FI["srv_p99"]])
        err = float(last_raw[fe, FI["srv_err"]])
        cnt = float(last_raw[fe, FI["srv_count"]])
        breaching = (p99 > self.slo["p99_ms"] or err > self.slo["error_rate"]
                     or cnt < self.slo["min_count"])
        self.latest = {
            "window_start": int(window["window_start"]), "failure_probability": prob,
            "alert": prob >= self.threshold, "threshold": self.threshold,
            "estimated_seconds_to_failure": ttf_s if prob >= self.threshold else None,
            "service_risk": dict(zip(SERVICES, service_risk(last_norm).round(2).tolist(),
                                     strict=True)),
            "horizon_s": self.bundle["horizon"] * self.bundle["window_s"],
            "frontend_p99_ms": p99, "frontend_error_rate": err,
            "frontend_rps": cnt / self.bundle["window_s"], "slo_breach_now": bool(breaching),
            "service_p95_ms": {s: float(last_raw[i, FI["srv_p95"]] or last_raw[i, FI["in_p95"]])
                               for i, s in enumerate(SERVICES)},
            "mitigation": suggest_mitigation(last_norm, last_raw, self.slo),
            "inference_seconds": latency,
        }
        return self.latest
