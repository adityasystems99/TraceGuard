"""End-to-end check that the pieces fit together:

collector-format windows -> dataset build -> training protocol (CV + final fit) ->
serving bundle -> live Predictor -> FastAPI, and that the live score for a window equals the
offline score for the same window (no train/serve skew).
"""

import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from traceguard.collect.consumer import windows_to_rows
from traceguard.collect.windows import summarize
from traceguard.data import dataset as D
from traceguard.models.train import run_one
from traceguard.serve.predictor import Predictor, export_bundle

W, T = 10, 1100
T0 = 1_800_000_000


def synth_windows(rng):
    """Normal traffic plus ramping 'net-delay' faults on productcatalog that end in a frontend
    SLO breach; late in the run a different ('net-loss') fault type appears."""
    episodes, mult = [], np.ones(T)
    for k, w0 in enumerate(range(40, T - 30, 55)):
        fault = "net-loss" if w0 > 0.75 * T else "net-delay"
        mult[w0:w0 + 14] = np.linspace(1.5, 20, 14)
        episodes.append({"event": "episode_end", "episode": f"e{k}", "fault": fault,
                         "target": "productcatalogservice",
                         "start": float(T0 + w0 * W), "end": float(T0 + (w0 + 14) * W)})
    wins = []
    for t in range(T):
        pc = rng.gamma(4, 2.0, 60) * mult[t]
        fe = rng.gamma(9, 10.0, 60) + 2 * pc
        cart = rng.gamma(4, 1.0, 30)
        wins.append({
            "window_start": T0 + t * W,
            "services": {"frontend": summarize(fe.tolist(), 0),
                         "productcatalogservice": summarize(pc.tolist(), 0),
                         "cartservice": summarize(cart.tolist(), 0)},
            "edges": {"frontend->productcatalogservice": summarize(pc.tolist(), 0),
                      "frontend->cartservice": summarize(cart.tolist(), 0)},
        })
    return wins, episodes


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory):
    rng = np.random.default_rng(0)
    run = tmp_path_factory.mktemp("run")
    wins, episodes = synth_windows(rng)
    (run / "windows").mkdir()
    pd.DataFrame(windows_to_rows(wins)).to_parquet(run / "windows" / "part-00000.parquet")
    (run / "faults.jsonl").write_text("\n".join(json.dumps(e) for e in episodes),
                                      encoding="utf-8")
    cfg = D.DatasetConfig(lookback=6)
    D.save(D.build(run, cfg, ["net-delay"], ["net-loss"]), run)
    ds = D.load(run)
    results, score, info = run_one("transformer", ds, seed=0, epochs=4, pre_epochs=1,
                                   log=lambda s: None)
    bundle = run / "bundle.pt"
    export_bundle(bundle, info["model"], ds, results["threshold"], "transformer")
    return {"ds": ds, "results": results, "score": score, "info": info, "wins": wins,
            "bundle": bundle}


def test_dataset_has_incidents_in_every_split(pipeline):
    ds = pipeline["ds"]
    for split in ("train", "val", "test", "test_unseen"):
        assert ds["y"][ds["masks"][split]].sum() > 0, split


def test_training_protocol_outputs(pipeline):
    r, info = pipeline["results"], pipeline["info"]
    assert 1 <= info["epochs_chosen"] <= 4 and len(info["cv_mean_pr_auc_curve"]) == 4
    for split in ("val", "test", "test_unseen"):
        assert 0.0 <= r[split]["pr_auc"] <= 1.0
    # the ramp is an easy signal: the model must beat the positive base rate on seen faults
    y = pipeline["ds"]["y"][pipeline["ds"]["masks"]["test"]]
    assert r["test"]["pr_auc"] > 1.5 * y.mean()


def test_live_predictor_matches_offline_score(pipeline):
    """Same window, same model: live (collector dicts) and offline (dataset tensor) agree."""
    ds, score = pipeline["ds"], pipeline["score"]
    p = Predictor(pipeline["bundle"])
    L = p.lookback
    t_end = len(pipeline["wins"]) - 1
    out = None
    for w in pipeline["wins"][t_end - L + 1:t_end + 1]:
        out = p.push(w)
    assert out is not None
    t_idx = int(np.flatnonzero(ds["times"] == pipeline["wins"][t_end]["window_start"])[0])
    assert out["failure_probability"] == pytest.approx(float(score[t_idx]), abs=1e-4)
    assert out["threshold"] == pytest.approx(pipeline["results"]["threshold"])


def test_api_serves_the_trained_bundle(pipeline, monkeypatch):
    monkeypatch.setenv("TG_BUNDLE", str(pipeline["bundle"]))
    monkeypatch.setenv("TG_CONSUME", "0")
    from traceguard.serve.app import app

    with TestClient(app) as client:
        assert client.get("/health").json()["model"] == "transformer"
        ds = pipeline["ds"]
        L = int(ds["config"]["lookback"])
        x = np.asarray(ds["X_raw"][-L:], dtype=float).tolist()
        r = client.post("/predict", json={"windows": x})
        assert r.status_code == 200, r.text
        assert 0.0 <= r.json()["failure_probability"] <= 1.0
        assert "traceguard_failure_probability" in client.get("/metrics").text
