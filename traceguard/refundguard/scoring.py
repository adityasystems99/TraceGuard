"""Explainable refund-claim scoring with three possible outcomes and no reject path.

  approve                  pay the refund
  request_live_recording   ask the customer to film the item again in the app's live flow
  human_review             a person looks at the claim

There is deliberately no "reject": a model can be wrong, and a wrong rejection accuses an
honest customer. The worst a claim can get from this code is a human's attention. Decision is
a Literal of exactly these three values, and `decide` is the only place that makes one.

The score is a logistic regression over the signal features (see signals.py), so every
decision can be explained as "these signals pushed the score up". A few hard rules can only
raise the outcome (e.g. a re-used video always goes to a human), never lower it and never
reject. Thresholds are chosen on validation claims to cap how often honest customers are asked
for more (see evaluate.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from sklearn.linear_model import LogisticRegression

from traceguard.refundguard.signals import ALL_FIELDS, Claim, features, medians

Decision = Literal["approve", "request_live_recording", "human_review"]
ORDER_OF = {"approve": 0, "request_live_recording": 1, "human_review": 2}
DECISIONS: tuple[Decision, ...] = ("approve", "request_live_recording", "human_review")
ALL_SIGNALS = ALL_FIELDS

PLAIN = {
    "c2pa_valid": "provenance (C2PA)", "capture_after_delivery": "capture time vs delivery",
    "hash_seen_before": "video seen in an earlier claim", "synthetic_score": "AI/edit detector",
    "live_capture": "live capture", "account_age_days": "account age",
    "claims_last_90d": "claims in the last 90 days", "refund_rate": "refund rate",
    "order_value": "order value", "delivered": "delivery scan",
    "days_since_delivery": "days since delivery",
}


def hard_rules(c: Claim) -> list[tuple[Decision, str]]:
    """Rules that set a minimum outcome. None of them can reject."""
    out: list[tuple[Decision, str]] = []
    if c.hash_seen_before:
        out.append(("human_review", "the same video was used in an earlier claim"))
    if c.delivered is False:
        out.append(("human_review", "no delivery scan: a damaged-item claim needs a person"))
    if c.synthetic_score is not None and c.synthetic_score >= 0.9:
        out.append(("request_live_recording" if not c.live_capture else "human_review",
                    f"the AI/edit detector scored the video {c.synthetic_score:.2f}"))
    return out


@dataclass
class Scorer:
    signals: tuple[str, ...] = ALL_SIGNALS
    t_ask: float = 0.5      # score >= t_ask -> request_live_recording
    t_review: float = 0.8   # score >= t_review -> human_review
    model: LogisticRegression = field(default_factory=lambda: LogisticRegression(
        max_iter=2000, class_weight="balanced"))
    names: list[str] = field(default_factory=list)
    fill: dict[str, float] = field(default_factory=dict)  # unknown -> honest training median

    def _x(self, claims: list[Claim]) -> np.ndarray:
        return np.array([features(c, self.signals, self.fill)[0] for c in claims])

    def fit(self, claims: list[Claim], y: np.ndarray) -> Scorer:
        self.fill = medians([c for c, label in zip(claims, y, strict=True) if label == 0],
                            self.signals)
        self.names = features(claims[0], self.signals)[1]
        self.model.fit(self._x(claims), y)
        return self

    def score(self, claims: list[Claim]) -> np.ndarray:
        return self.model.predict_proba(self._x(claims))[:, 1]

    def reasons(self, c: Claim, k: int = 3) -> list[str]:
        """The k signals that pushed this claim's score up the most compared with a typical
        honest claim: coefficient x (value - honest median), in log-odds. Unknown signals sit
        at the honest median, so they never appear here."""
        x, names = features(c, self.signals, self.fill)
        base = np.array([self.fill.get(n, 0.0) for n in names])
        contrib = self.model.coef_[0] * (np.array(x) - base)
        out = []
        for i in np.argsort(-contrib)[:k]:
            if contrib[i] <= 0.05:
                break
            v = getattr(c, names[i])
            shown = ("yes" if v else "no") if isinstance(v, bool) else f"{v:g}"
            out.append(f"{PLAIN[names[i]]} = {shown} raised the score by {contrib[i]:.2f} "
                       "vs a typical honest claim")
        return out or ["no signal raised the score above a typical honest claim"]

    def decide(self, c: Claim) -> dict:
        """Outcome + score + reasons for one claim. Never returns anything but a Decision."""
        p = float(self.score([c])[0])
        base: Decision = ("human_review" if p >= self.t_review else
                          "request_live_recording" if p >= self.t_ask else "approve")
        why = [f"score {p:.2f} (ask >= {self.t_ask:.2f}, review >= {self.t_review:.2f})"]
        if base == "request_live_recording" and c.live_capture:
            base = "human_review"  # already filmed live: asking again would not add anything
            why.append("already recorded live, so a person reviews instead of asking again")
        final: Decision = base
        for floor, text in hard_rules(c):
            why.append(f"rule: {text}")
            if ORDER_OF[floor] > ORDER_OF[final]:
                final = floor
        assert final in DECISIONS
        return {"claim_id": c.claim_id, "decision": final, "score": round(p, 3),
                "reasons": why + self.reasons(c)}
