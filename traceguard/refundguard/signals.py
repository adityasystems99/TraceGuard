"""Signals RefundGuard reads from a refund claim ("my item arrived damaged", with a video).

Every signal may be missing, and missing means *unknown*, never suspicious: an old phone that
writes no provenance data or a customer who has never claimed before must not look worse for
it. So an unknown signal is filled with its typical *honest* value (the median over honest
training claims), and there is no "was it known?" feature the model could learn to distrust.
This is a policy, not a statistical optimum: a Bayesian model would rank a claim with less
evidence above honest claims that were cleared by their evidence. Fraud whose signals are
missing is therefore harder to catch; evaluate.py reports what that costs.

Video signals
  c2pa_valid          the video carries a valid C2PA provenance manifest (True/False/None)
  capture_after_delivery  capture time (metadata) is after the delivery scan (True/False/None)
  hash_seen_before    the same video hash appeared in an earlier claim (True/False/None)
  synthetic_score     an AI-generated / edited video detector's score 0..1 (None if not run)
  live_capture        recorded in the app's live-capture flow, not uploaded (True/False/None)
Behaviour signals
  account_age_days, claims_last_90d, refund_rate (refunds / orders, 0..1)
Order facts
  order_value, delivered (scan confirmed), days_since_delivery
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

VIDEO = ("c2pa_valid", "capture_after_delivery", "hash_seen_before", "synthetic_score",
         "live_capture")
BEHAVIOUR = ("account_age_days", "claims_last_90d", "refund_rate")
ORDER = ("order_value", "delivered", "days_since_delivery")
ALL_FIELDS = VIDEO + BEHAVIOUR + ORDER


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_id: str
    c2pa_valid: bool | None = None
    capture_after_delivery: bool | None = None
    hash_seen_before: bool | None = None
    synthetic_score: float | None = Field(None, ge=0.0, le=1.0)
    live_capture: bool | None = None
    account_age_days: float | None = Field(None, ge=0)
    claims_last_90d: int | None = Field(None, ge=0)
    refund_rate: float | None = Field(None, ge=0.0, le=1.0)
    order_value: float | None = Field(None, ge=0)
    delivered: bool | None = None
    days_since_delivery: float | None = Field(None, ge=0)


# feature name -> (signal, transform). Booleans become -1/+1 so that "unknown" can sit at 0.
def _b(v):
    return 1.0 if v else -1.0


TRANSFORMS = {
    "c2pa_valid": _b,
    "capture_after_delivery": _b,
    "hash_seen_before": _b,
    "synthetic_score": lambda v: 2.0 * v - 1.0,
    "live_capture": _b,
    "account_age_days": lambda v: math.log1p(v) / math.log1p(3650),
    "claims_last_90d": lambda v: min(v, 10) / 10.0,
    "refund_rate": lambda v: v,
    "order_value": lambda v: math.log1p(v) / math.log1p(5000),
    "delivered": _b,
    "days_since_delivery": lambda v: min(v, 60) / 60.0,
}


def features(claim: Claim, signals: tuple[str, ...] = ALL_FIELDS,
             fill: dict[str, float] | None = None) -> tuple[list[float], list[str]]:
    """Feature vector: each signal's transformed value, fill[signal] when unknown (default 0)."""
    fill = fill or {}
    x = [TRANSFORMS[s](getattr(claim, s)) if getattr(claim, s) is not None
         else fill.get(s, 0.0) for s in signals]
    return x, list(signals)


def medians(claims: list[Claim], signals: tuple[str, ...]) -> dict[str, float]:
    """Median transformed value of each signal over the claims where it is known."""
    out = {}
    for s in signals:
        vals = sorted(TRANSFORMS[s](getattr(c, s)) for c in claims if getattr(c, s) is not None)
        out[s] = vals[len(vals) // 2] if vals else 0.0
    return out
