"""A synthetic refund-claims generator (there is no real claims data in this project).

Everything RefundGuard is evaluated on comes from here, so its results measure the method
under these assumptions, not real-world accuracy. The assumptions are written out below so
they can be argued with:

- 10% of claims are fraudulent. Fraud comes in four kinds: a re-used video (its hash was seen
  before), an AI-generated or edited video, a serial claimer (behaviour), and "clean" fraud that
  looks like an honest claim on every signal (undetectable by design, 20% of fraud).
- Honest claims are not all spotless: detectors give false positives, many phones write no
  provenance data, some honest customers are new or claim often, and a few re-submit the same
  video after a support mix-up. These create the false accusations the evaluation counts.
- Many signals are missing for honest and fraudulent claims alike (no C2PA on most phones,
  detector not always run, live capture used by a minority). Missing carries no label signal
  except where stated (fraudsters avoid live capture a bit more often).
"""

from __future__ import annotations

import numpy as np

from traceguard.refundguard.signals import Claim

FRAUD_RATE = 0.10
FRAUD_KINDS = {"reused_video": 0.25, "synthetic_video": 0.30, "serial_claimer": 0.25,
               "clean": 0.20}


def _maybe(rng, value, p_known: float):
    return value if rng.random() < p_known else None


def generate(n: int = 6000, seed: int = 0) -> tuple[list[Claim], np.ndarray, list[str]]:
    """Return (claims, labels 1=fraud, kinds)."""
    rng = np.random.default_rng(seed)
    claims, y, kinds = [], [], []
    for i in range(n):
        fraud = rng.random() < FRAUD_RATE
        kind = rng.choice(list(FRAUD_KINDS), p=list(FRAUD_KINDS.values())) if fraud else "honest"
        honest_like = kind in ("honest", "clean")  # clean fraud is drawn exactly like honest
        live = rng.random() < (0.30 if honest_like else 0.12)
        # provenance: most phones write none; a valid manifest is rare and slightly less common
        # for edited videos (editing breaks the signature)
        c2pa_known = rng.random() < 0.35
        c2pa = (rng.random() < (0.25 if kind == "synthetic_video" else 0.85)) if c2pa_known \
            else None
        if kind == "synthetic_video":
            synth = float(np.clip(rng.normal(0.80, 0.15), 0, 1))
        else:
            synth = float(np.clip(rng.beta(1.5, 8.0), 0, 1))  # honest: mostly low, long tail
        reused = kind == "reused_video" or (kind == "honest" and rng.random() < 0.01)
        after = not (kind == "synthetic_video" and rng.random() < 0.35) and rng.random() > 0.02
        if kind == "serial_claimer":
            age, claims90, rate = rng.exponential(60), int(rng.poisson(4) + 2), rng.beta(5, 5)
        else:
            age = rng.exponential(700) if rng.random() > 0.15 else rng.exponential(20)
            claims90, rate = int(rng.poisson(0.3)), float(rng.beta(1, 15))
        value = float(rng.lognormal(3.8 if honest_like else 4.1, 0.9))
        delivered = rng.random() > (0.01 if honest_like else 0.04)
        days = float(rng.exponential(4 if honest_like else 6))
        claims.append(Claim(
            claim_id=f"c{seed}-{i:05d}",
            c2pa_valid=c2pa,
            capture_after_delivery=_maybe(rng, bool(after), 0.75),
            hash_seen_before=_maybe(rng, bool(reused), 0.95),
            synthetic_score=_maybe(rng, round(synth, 3), 0.80),
            live_capture=live,
            account_age_days=_maybe(rng, round(float(age), 1), 0.98),
            claims_last_90d=_maybe(rng, claims90, 0.98),
            refund_rate=_maybe(rng, round(float(rate), 3), 0.90),
            order_value=round(value, 2),
            delivered=_maybe(rng, bool(delivered), 0.97),
            days_since_delivery=_maybe(rng, round(days, 1), 0.97),
        ))
        y.append(int(fraud))
        kinds.append(str(kind))
    return claims, np.array(y), kinds
