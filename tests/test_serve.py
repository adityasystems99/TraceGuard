import numpy as np
import pytest
import torch
from fastapi.testclient import TestClient

from traceguard.collect.windows import summarize
from traceguard.data.dataset import FEATURES, SERVICES
from traceguard.models.neural import CallGraphTransformer
from traceguard.serve.predictor import Predictor, export_bundle, suggest_mitigation

N, F, L = len(SERVICES), len(FEATURES), 4
SLO = {"p99_ms": 500.0, "error_rate": 0.05, "min_count": 20.0}


@pytest.fixture()
def bundle(tmp_path):
    adj = np.zeros((N, N), dtype=np.float32)
    adj[0, 1:] = 1
    model = CallGraphTransformer(N, F, L, torch.from_numpy(adj))
    ds = {"config": {"lookback": L, "horizon": 6, "window_s": 10}, "adj": adj,
          "scaler_med": np.zeros((N, F), np.float32), "scaler_scale": np.ones((N, F), np.float32),
          "slo": SLO}
    path = tmp_path / "bundle.pt"
    export_bundle(path, model, ds, threshold=0.5, name="transformer")
    return path


def window(t, p95=100.0, count=100):
    return {"window_start": t,
            "services": {"frontend": summarize([p95] * count, 0)},
            "edges": {"frontend->cartservice": summarize([5.0] * 10, 0)}}


def test_predictor_buffers_then_predicts(bundle):
    p = Predictor(bundle)
    outs = [p.push(window(1000 + 10 * i)) for i in range(L)]
    assert outs[:-1] == [None] * (L - 1)
    pred = outs[-1]
    assert 0.0 <= pred["failure_probability"] <= 1.0
    assert pred["frontend_p99_ms"] == 100.0 and not pred["slo_breach_now"]
    assert pred["inference_seconds"] > 0


def test_mitigation_traffic_drop_and_latency():
    raw = np.zeros((N, F), np.float32)
    raw[0, FEATURES.index("srv_count")] = 0
    assert suggest_mitigation(np.zeros((N, F)), raw, SLO)["symptom"] == "traffic drop"
    raw[0, FEATURES.index("srv_count")] = 100
    z = np.zeros((N, F))
    z[3, FEATURES.index("in_p95")] = 8
    m = suggest_mitigation(z, raw, SLO)
    assert m["service"] == SERVICES[3] and m["symptom"] == "latency rising"


def test_api_endpoints(bundle, monkeypatch):
    monkeypatch.setenv("TG_BUNDLE", str(bundle))
    monkeypatch.setenv("TG_CONSUME", "0")
    from traceguard.serve.app import app

    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert client.get("/predict").status_code == 503  # no live windows yet
        r = client.post("/predict", json={"windows": np.zeros((L, N, F)).tolist()})
        assert r.status_code == 200 and 0 <= r.json()["failure_probability"] <= 1
        assert client.post("/predict", json={"windows": [[[0.0]]]}).status_code == 422
        assert "traceguard_alert_threshold 0.5" in client.get("/metrics").text
        cors = client.get("/health", headers={"Origin": "https://example.vercel.app"})
        assert cors.headers.get("access-control-allow-origin") == "*"
