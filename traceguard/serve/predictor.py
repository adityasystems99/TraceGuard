"""Live predictor: rolling window buffer + model. Pure Python (no web or Kafka code), so it is
easy to unit-test and to benchmark.

A *bundle* is everything inference needs, saved by `export_bundle`: model weights and
hyper-parameters, call graph, scaler, alert threshold and SLO.
"""

from __future__ import annotations

import logging
import os
import time
from collections import deque
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from traceguard.collect.consumer import windows_to_rows
from traceguard.data.dataset import FEATURES, SERVICES, apply_scaler, build_tensor, transform
from traceguard.models.baselines import slo_proximity_score
from traceguard.rootcause import (
    rank_suspects,
    rank_suspects_path,
    service_risk,
    suspect_service,
    top_signals,
)
from traceguard.serve.alerting import AlertPolicy
from traceguard.serve.bundle import load_verified
from traceguard.serve.manifest import (
    build_manifest,
    default_manifest_path,
    sha256_file,
    write_manifest,
)

FI = {f: i for i, f in enumerate(FEATURES)}
DRIFT_Z = 6.0  # |z| above this on a scaled input counts as "outside the training range"
log = logging.getLogger("traceguard.serve.predictor")


def export_bundle(path: Path, model, ds: dict, threshold: float, name: str,
                  source_run: str | None = None) -> None:
    """Save the serving bundle and its manifest (<bundle>.json with the file's sha256)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    bundle = {
        "name": name, "state_dict": model.state_dict(), "threshold": float(threshold),
        "lookback": int(ds["config"]["lookback"]), "horizon": int(ds["config"]["horizon"]),
        "window_s": int(ds["config"]["window_s"]), "use_graph": model.use_graph,
        "adj": np.asarray(ds["adj"]), "scaler_med": np.asarray(ds["scaler_med"]),
        "scaler_scale": np.asarray(ds["scaler_scale"]),
        "slo": {k: float(v) for k, v in ds["slo"].items()},
        "services": SERVICES, "features": FEATURES,
    }
    torch.save(bundle, path)
    write_manifest(build_manifest(bundle, sha256_file(path), source_run=source_run),
                   default_manifest_path(path))


def window_to_row(window: dict) -> np.ndarray:
    """One aggregated window (from WindowAggregator) -> raw feature matrix [N, F]."""
    rows = windows_to_rows([window])
    if not rows:
        return np.zeros((len(SERVICES), len(FEATURES)), dtype=np.float32)
    _, X, _, _ = build_tensor(pd.DataFrame(rows))
    return X[0]


def suggest_mitigation(x_norm_last: np.ndarray, x_raw_last: np.ndarray, slo: dict,
                       service: str | None = None) -> dict:
    """Name the most abnormal service and a *suggested* first action.

    This is a heuristic pointer for the on-call engineer, not an automatic remediation, and it
    has not been tested to prevent failures. `service` is the top-ranked suspect (default: the
    plain z-score rule)."""
    lat = [FI["srv_p95"], FI["in_p95"]]
    err = [FI["srv_err"], FI["in_err"]]
    lat_z = x_norm_last[:, lat].max(axis=1)
    err_z = x_norm_last[:, err].max(axis=1)
    fe = SERVICES.index("frontend")
    if x_raw_last[fe, FI["srv_count"]] < slo["min_count"]:
        return {"service": "frontend", "symptom": "traffic drop",
                "suggestion": "Check frontend pods/ingress (kubectl get pods -l app=frontend); "
                              "consider restarting or scaling the frontend."}
    i = suspect_service(x_norm_last) if service is None else SERVICES.index(service)
    s = SERVICES[i]
    if err_z[i] > 3 and err_z[i] >= lat_z[i]:
        return {"service": s, "symptom": "error rate rising",
                "suggestion": f"Inspect {s} logs/recent changes; consider rollback or restart."}
    return {"service": s, "symptom": "latency rising",
            "suggestion": f"Check {s} CPU/network; consider scaling out {s} "
                          f"(kubectl scale deploy/{s} --replicas=2)."}


def fallback_bundle() -> dict:
    """Settings for the fallback detector, from env vars (defaults = the full run's SLO)."""
    env = os.environ.get
    return {"name": "fallback-slo-proximity-rule", "threshold": float(env("TG_FALLBACK_THRESHOLD",
                                                                          "0.8")),
            "lookback": 6, "horizon": 6, "window_s": 10, "services": SERVICES,
            "features": FEATURES,
            "slo": {"p99_ms": float(env("TG_SLO_P99_MS", "1200")),
                    "error_rate": float(env("TG_SLO_ERROR_RATE", "0.05")),
                    "min_count": float(env("TG_SLO_MIN_COUNT", "32"))}}


def buffer_zscores(raw: np.ndarray) -> np.ndarray:
    """Robust z of the last window vs the buffer itself [N, F] (fallback mode has no scaler)."""
    x = transform(raw)
    med = np.median(x, axis=0)
    mad = np.median(np.abs(x - med), axis=0) * 1.4826 + 0.1
    return (x[-1] - med) / mad


class Predictor:
    """Rolling buffer + model, with a fallback detector.

    mode "model":    the exported Transformer scores each window (failure probability).
    mode "fallback": the bundle failed to load, or inference raised. A static SLO-proximity rule
                     (frontend p99 / error rate / traffic vs the SLO) scores the window instead,
                     and every output and alert is marked mode="fallback".
    In both modes `risk_ratio` = score / threshold, so 1.0 always means "alerting"."""

    def __init__(self, bundle_path: Path, manifest_path: Path | None = None,
                 require_manifest: bool = False):
        self.mode, self.load_error, self.model = "model", None, None
        self.manifest: dict | None = None
        self.sha256: str | None = None
        manifest_path = manifest_path or default_manifest_path(Path(bundle_path))
        try:
            loaded = load_verified(Path(bundle_path), manifest_path, require_manifest)
            b, self.model, self.manifest = loaded.bundle, loaded.model, loaded.manifest
            self.med = np.asarray(b["scaler_med"], dtype=np.float32)
            self.scale = np.asarray(b["scaler_scale"], dtype=np.float32)
            self.sha256 = loaded.sha256
            self.version = loaded.sha256[:12]
        except Exception as e:  # missing/corrupt/invalid bundle: the caller decides (exit or
            # serve with the fallback rule, see app.py and TG_MODEL_REQUIRED)
            self.mode, self.load_error, self.model = "fallback", str(e) or repr(e), None
            b = fallback_bundle()
            self.version = "fallback"
        self.bundle = b
        self.lookback, self.threshold, self.slo = b["lookback"], b["threshold"], b["slo"]
        torch.set_num_threads(2)
        self.buffer: deque = deque(maxlen=self.lookback)  # (window_start, raw [N, F])
        self.latest: dict | None = None
        self.policy = AlertPolicy()
        self.events: list[dict] = []  # alert events not yet published
        self.inference_failures = 0  # windows scored by the fallback rule although a model is
        # loaded (inference raised)

    @property
    def manifest_version(self) -> str | None:
        return self.manifest["version"] if self.manifest else None

    def observe(self, window: dict) -> None:
        """Add a window to the buffer without scoring it (used while replaying windows that
        were already published by an earlier owner of the stream)."""
        self.buffer.append((window["window_start"], window_to_row(window)))

    def reset_buffer(self) -> None:
        self.buffer.clear()

    def predict_raw(self, raw_windows: np.ndarray) -> float:
        """raw_windows [L, N, F] of raw values -> failure probability (model mode only)."""
        return self.predict_both(raw_windows)[0]

    def predict_both(self, raw_windows: np.ndarray) -> tuple[float, float]:
        """-> (failure probability, estimated seconds to failure)."""
        if self.model is None:
            raise RuntimeError(f"no model loaded: {self.load_error}")
        x = apply_scaler(transform(raw_windows), self.med, self.scale)
        with torch.no_grad():
            logit, ttf_min = self.model.forward_both(torch.from_numpy(x[None]))
        return float(torch.sigmoid(logit).item()), max(float(ttf_min.item()) * 60.0, 0.0)

    def _score(self, raw: np.ndarray) -> tuple[str, float, float | None, float | None,
                                               np.ndarray, float]:
        """-> (mode, risk_ratio, probability, ttf_s, normalized last window, threshold)."""
        if self.model is not None:
            try:
                prob, ttf_s = self.predict_both(raw)
                norm = apply_scaler(transform(raw[-1:]), self.med, self.scale)[0]
                return "model", prob / self.threshold, prob, ttf_s, norm, self.threshold
            except Exception as e:
                self.load_error = f"inference failed: {e!r}"
                self.inference_failures += 1
                log.error("model inference failed; window scored by the fallback rule",
                          extra={"error": repr(e)[:500]})
        fb = fallback_bundle()
        score = float(slo_proximity_score(raw[-1:], self.slo)[0])
        return ("fallback", score / fb["threshold"], None, None, buffer_zscores(raw),
                fb["threshold"])

    def push(self, window: dict) -> dict | None:
        """Add a finished window; return a prediction once the buffer holds L windows."""
        self.buffer.append((window["window_start"], window_to_row(window)))
        if len(self.buffer) < self.lookback:
            return None
        raw = np.stack([r for _, r in self.buffer])
        t0 = time.perf_counter()
        mode, ratio, prob, ttf_s, last_norm, thr = self._score(raw)
        latency = time.perf_counter() - t0
        last_raw = raw[-1]
        fe = SERVICES.index("frontend")
        p99 = float(last_raw[fe, FI["srv_p99"]])
        err = float(last_raw[fe, FI["srv_err"]])
        cnt = float(last_raw[fe, FI["srv_count"]])
        breaching = (p99 > self.slo["p99_ms"] or err > self.slo["error_rate"]
                     or cnt < self.slo["min_count"])
        alert = ratio >= 1.0
        w0 = int(window["window_start"])
        adj = self.bundle.get("adj")  # call-path rule when the call graph is known (model mode)
        suspects = rank_suspects(last_norm) if adj is None else rank_suspects_path(last_norm, adj)
        rule = "z-score" if adj is None else "call-path"
        signals = top_signals(last_norm)
        drift = float(np.mean(np.abs(last_norm) > DRIFT_Z)) if last_norm.size else 0.0
        events = self.policy.update(w0, ratio, {"mode": mode, "suspects": suspects,
                                                "ranking_rule": rule,
                                                "top_signals": signals,
                                                "model_version": self.version})
        self.events.extend(events)
        self.latest = {
            "window_start": w0, "mode": mode, "model_version": self.version,
            "failure_probability": prob, "risk_ratio": ratio, "alert": alert, "threshold": thr,
            "incident_id": self.policy.incident_id,
            "estimated_seconds_to_failure": ttf_s if (alert and ttf_s is not None) else None,
            "service_risk": dict(zip(SERVICES, service_risk(last_norm).round(2).tolist(),
                                     strict=True)),
            "suspects": suspects, "ranking_rule": rule, "top_signals": signals,
            "horizon_s": self.bundle["horizon"] * self.bundle["window_s"],
            "frontend_p99_ms": p99, "frontend_error_rate": err,
            "frontend_rps": cnt / self.bundle["window_s"], "slo_breach_now": bool(breaching),
            "service_p95_ms": {s: float(last_raw[i, FI["srv_p95"]] or last_raw[i, FI["in_p95"]])
                               for i, s in enumerate(SERVICES)},
            "service_caller_p95_ms": {s: float(last_raw[i, FI["in_p95"]])
                                      for i, s in enumerate(SERVICES)},
            "mitigation": suggest_mitigation(last_norm, last_raw, self.slo,
                                             suspects[0]["service"]),
            "inference_seconds": latency,
            "input_drift_ratio": drift,
        }
        return self.latest
