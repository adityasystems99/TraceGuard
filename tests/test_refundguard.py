"""RefundGuard: signals, no-reject guarantee, hard rules, missing = unknown, evaluation."""

import json
from typing import get_args

import numpy as np
import pytest
from pydantic import ValidationError

from traceguard.refundguard.data import generate
from traceguard.refundguard.evaluate import run
from traceguard.refundguard.scoring import DECISIONS, Decision, Scorer, hard_rules
from traceguard.refundguard.signals import ALL_FIELDS, Claim, features


@pytest.fixture(scope="module")
def scorer():
    claims, y, _ = generate(2000, seed=3)
    s = Scorer().fit(claims, y)
    s.t_ask, s.t_review = 0.6, 0.85
    return s


def test_signal_validation_and_missing_fill():
    with pytest.raises(ValidationError):
        Claim(claim_id="x", synthetic_score=1.5)
    with pytest.raises(ValidationError):
        Claim(claim_id="x", surprise_field=1)
    x, names = features(Claim(claim_id="x"), fill={"synthetic_score": -0.7})
    assert len(x) == len(names) == len(ALL_FIELDS)
    assert x[names.index("synthetic_score")] == -0.7 and x[names.index("c2pa_valid")] == 0.0


def test_decision_type_has_no_reject():
    assert set(get_args(Decision)) == set(DECISIONS) == {
        "approve", "request_live_recording", "human_review"}


def test_no_input_produces_a_rejection(scorer):
    """Fuzz: random, extreme and empty claims only ever get one of the three outcomes."""
    rng = np.random.default_rng(0)
    seen = set()
    choices = {
        "c2pa_valid": [True, False, None], "capture_after_delivery": [True, False, None],
        "hash_seen_before": [True, False, None], "live_capture": [True, False, None],
        "delivered": [True, False, None],
        "synthetic_score": [None, 0.0, 1.0, 0.95, 0.5], "account_age_days": [None, 0, 1e6],
        "claims_last_90d": [None, 0, 500], "refund_rate": [None, 0.0, 1.0],
        "order_value": [None, 0, 1e7], "days_since_delivery": [None, 0, 1e4]}
    for i in range(3000):
        kw = {k: v[rng.integers(len(v))] for k, v in choices.items()}
        out = scorer.decide(Claim(claim_id=f"f{i}", **kw))
        assert out["decision"] in DECISIONS
        assert 0.0 <= out["score"] <= 1.0 and out["reasons"]
        seen.add(out["decision"])
    assert seen == set(DECISIONS)  # the fuzz reached every outcome


def test_hard_rules_only_raise(scorer):
    clean = dict(c2pa_valid=True, capture_after_delivery=True, hash_seen_before=False,
                 synthetic_score=0.05, live_capture=False, account_age_days=2000,
                 claims_last_90d=0, refund_rate=0.0, order_value=30, delivered=True,
                 days_since_delivery=1)
    assert scorer.decide(Claim(claim_id="ok", **clean))["decision"] == "approve"
    reused = scorer.decide(Claim(claim_id="r", **{**clean, "hash_seen_before": True}))
    assert reused["decision"] == "human_review"
    assert any("earlier claim" in r for r in reused["reasons"])
    fake = scorer.decide(Claim(claim_id="s", **{**clean, "synthetic_score": 0.95}))
    assert fake["decision"] in ("request_live_recording", "human_review")
    live = scorer.decide(Claim(claim_id="l", **{**clean, "synthetic_score": 0.95,
                                                "live_capture": True}))
    assert live["decision"] == "human_review"  # never asks for a live recording twice
    assert all(d in DECISIONS for d, _ in hard_rules(Claim(claim_id="z", delivered=False)))


def test_missing_signals_are_not_suspicious(scorer):
    empty = scorer.decide(Claim(claim_id="empty"))
    assert empty["decision"] == "approve"
    known_good = scorer.decide(Claim(claim_id="k", synthetic_score=0.1, c2pa_valid=True))
    unknown = scorer.decide(Claim(claim_id="u"))
    assert unknown["score"] <= known_good["score"] + 0.15


def test_evaluation_writes_report(tmp_path):
    r = run(800, seed=5, out_dir=tmp_path)
    for f in ("report.json", "report.md", "review_queue.json"):
        assert (tmp_path / f).exists()
    assert set(r["signal_sets"]) == {"video_only", "all_signals"}
    a = r["signal_sets"]["all_signals"]
    for k in ("flagged_precision", "flagged_recall", "honest_review_rate", "fraud_approved_rate"):
        assert a[k] is None or 0.0 <= a[k] <= 1.0
    assert set(a["decisions_honest"]) <= set(DECISIONS)
    q = json.loads((tmp_path / "review_queue.json").read_text(encoding="utf-8"))
    assert q["claims"] and all(c["decision"] in DECISIONS for c in q["claims"])
    assert "SYNTHETIC" in (tmp_path / "report.md").read_text(encoding="utf-8")
