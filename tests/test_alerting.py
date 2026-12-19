import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from traceguard.collect.windows import summarize
from traceguard.data.dataset import FEATURES, SERVICES
from traceguard.resilience import CircuitBreaker, CircuitOpenError, retry
from traceguard.rootcause import rank_suspects, rank_suspects_path, suspect_service, top_signals
from traceguard.serve.alerting import AlertPolicy
from traceguard.serve.predictor import Predictor
from traceguard.serve.publish import ALERT_TOPIC, RISK_TOPIC, Publisher

N, F = len(SERVICES), len(FEATURES)


# ---------- alert policy
def run(policy, ratios):
    events = []
    for i, r in enumerate(ratios):
        events += policy.update(10 * i, r)
    return events


def test_flickering_score_gives_one_incident():
    ev = run(AlertPolicy(clear_windows=3), [0.1, 1.2, 0.3, 1.5, 0.2, 1.1, 0.9, 2.0, 0.1, 0.1, 0.1])
    assert [e["type"] for e in ev] == ["incident_opened", "incident_closed"]
    assert ev[0]["incident_id"] == ev[1]["incident_id"] == "inc-10"
    assert ev[1]["peak_risk_ratio"] == 2.0


def test_hysteresis_band_does_not_close():
    # 0.6-0.9 is below the alert line but above off_ratio=0.5: not "clear", stays open
    ev = run(AlertPolicy(off_ratio=0.5, clear_windows=2), [1.0, 0.7, 0.8, 0.6, 0.9])
    assert [e["type"] for e in ev] == ["incident_opened"]


def test_gap_rearms_a_new_incident():
    ev = run(AlertPolicy(clear_windows=2), [1.0, 0.1, 0.1, 0.1, 1.3])
    assert [e["type"] for e in ev] == ["incident_opened", "incident_closed", "incident_opened"]
    assert ev[0]["incident_id"] != ev[2]["incident_id"]


# ---------- resilience
def test_retry_backs_off_then_succeeds():
    calls, sleeps = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("down")
        return "ok"

    assert retry(flaky, attempts=3, base_s=0.1, sleep=sleeps.append) == "ok"
    assert len(sleeps) == 2 and 0.05 <= sleeps[0] <= 0.1 and 0.1 <= sleeps[1] <= 0.2


def test_retry_gives_up():
    with pytest.raises(ConnectionError):
        retry(lambda: (_ for _ in ()).throw(ConnectionError()), attempts=2, sleep=lambda s: None)


def test_circuit_breaker_opens_and_half_opens():
    now = [0.0]
    cb = CircuitBreaker("x", max_failures=2, reset_s=10, clock=lambda: now[0])

    def boom():
        raise OSError()

    for _ in range(2):
        with pytest.raises(OSError):
            cb.call(boom)
    assert cb.state == "open"
    with pytest.raises(CircuitOpenError):
        cb.call(lambda: 1)
    now[0] = 11
    assert cb.state == "half-open" and cb.call(lambda: 7) == 7 and cb.state == "closed"


# ---------- root-cause ranking
def test_rank_suspects_matches_suspect_service():
    rng = np.random.default_rng(0)
    for _ in range(50):
        z = rng.normal(0, 2, (N, F))
        assert SERVICES.index(rank_suspects(z)[0]["service"]) == suspect_service(z)
    z = np.zeros((N, F))
    z[3, FEATURES.index("in_p95")] = 9
    z[5, FEATURES.index("srv_err")] = 4
    r = rank_suspects(z)
    assert [x["service"] for x in r[:2]] == [SERVICES[3], SERVICES[5]]
    assert r[0]["signal"] == "in_p95" and r[0]["score"] == 9.0
    assert top_signals(z, 1) == [{"service": SERVICES[3], "signal": "in_p95", "z": 9.0}]


def test_call_path_rule():
    S = SERVICES.index
    adj = np.zeros((N, N))
    for caller, callees in {"frontend": ["recommendationservice", "checkoutservice", "adservice"],
                            "recommendationservice": ["productcatalogservice"],
                            "checkoutservice": ["cartservice", "paymentservice", "emailservice"]
                            }.items():
        for c in callees:
            adj[S(caller), S(c)] = 1
    z = np.zeros((N, F))
    # chain: recommendation looks worst, but its callee productcatalog is elevated -> blame it
    z[S("recommendationservice"), FEATURES.index("srv_p95")] = 5.3
    z[S("productcatalogservice"), FEATURES.index("in_p95")] = 2.4
    assert [r["service"] for r in rank_suspects_path(z, adj)][:2] == [
        "productcatalogservice", "recommendationservice"]
    # common caller: checkout's callees all look slow from checkout's side, own spans normal
    z = np.zeros((N, F))
    for c in ("cartservice", "paymentservice", "emailservice"):
        z[S(c), FEATURES.index("in_p95")] = 9.0
    z[S("checkoutservice"), FEATURES.index("srv_p95")] = 2.2
    assert rank_suspects_path(z, adj)[0]["service"] == "checkoutservice"
    # nothing elevated downstream -> the frontend itself
    assert rank_suspects_path(np.zeros((N, F)), adj)[0]["service"] == "frontend"


# ---------- fallback detector
def win(t, p99=100.0, count=100):
    return {"window_start": t, "services": {"frontend": summarize([p99] * count, 0)},
            "edges": {"frontend->cartservice": summarize([5.0] * 10, 0)}}


def test_broken_bundle_uses_fallback_and_marks_alerts(tmp_path, monkeypatch):
    bad = tmp_path / "bundle.pt"
    bad.write_bytes(b"not a torch file")
    monkeypatch.setenv("TG_SLO_P99_MS", "500")
    p = Predictor(bad)
    assert p.mode == "fallback" and p.model is None
    preds = [p.push(win(1000 + 10 * i)) for i in range(p.lookback)]
    assert preds[-1]["mode"] == "fallback" and preds[-1]["failure_probability"] is None
    assert not preds[-1]["alert"]
    hot = p.push(win(2000, p99=480.0))  # 480/500 = 0.96 >= 0.8 threshold
    assert hot["alert"] and hot["incident_id"]
    assert p.events and p.events[0]["type"] == "incident_opened"
    assert p.events[0]["mode"] == "fallback"


# ---------- publisher
class FakeProducer:
    def __init__(self, fail=False):
        self.msgs, self.fail = [], fail

    def produce(self, topic, key, value, on_delivery=None):
        if self.fail:
            raise BufferError("queue full")
        self.msgs.append((topic, key.decode(), json.loads(value)))

    def poll(self, t):
        return 0

    def flush(self, t):
        return 0


def pred_stub(incident=None):
    return {"window_start": 10, "failure_probability": 0.2, "risk_ratio": 2.0, "horizon_s": 60,
            "mode": "model", "model_version": "abc", "incident_id": incident,
            "suspects": [{"service": "cartservice", "score": 5.0, "signal": "in_p95"}],
            "top_signals": []}


def test_publisher_sends_risk_and_alerts_keyed_by_incident():
    fp = FakeProducer()
    pub = Publisher("unused", producer=fp)
    pub.publish(pred_stub("inc-10"), [{"type": "incident_opened", "incident_id": "inc-10"}])
    assert [m[0] for m in fp.msgs] == [RISK_TOPIC, ALERT_TOPIC]
    assert fp.msgs[0][2]["suspect"] == "cartservice" and fp.msgs[1][1] == "inc-10"


def test_publisher_never_raises_and_breaker_opens():
    pub = Publisher("unused", producer=FakeProducer(fail=True))
    for _ in range(5):
        pub.publish(pred_stub(), [])
    assert pub.dropped == 5 and pub.breaker.state == "open"


# ---------- liveness / readiness
def test_healthz_readyz_fallback(tmp_path, monkeypatch):
    bad = tmp_path / "missing.pt"
    monkeypatch.setenv("TG_BUNDLE", str(bad))
    monkeypatch.setenv("TG_CONSUME", "0")
    from traceguard.serve.app import app

    with TestClient(app) as c:
        assert c.get("/healthz").json() == {"status": "alive"}
        r = c.get("/readyz").json()
        # contract: /readyz carries only {ready, checks, role}; the mode is on /health
        assert r["ready"] and c.get("/health").json()["mode"] == "fallback"
        assert c.post("/predict", json={"windows": [[[0.0]]]}).status_code == 503
        assert "traceguard_fallback_mode 1.0" in c.get("/metrics").text
