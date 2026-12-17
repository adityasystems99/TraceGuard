"""Evaluate RefundGuard on synthetic claims: one command, report in results/refundguard/.

  python -m traceguard.refundguard.evaluate [--n 6000] [--seed 0]

Train / validation / test = 60 / 20 / 20 % of the generated claims. The scorer is fit on train;
the two thresholds are chosen on validation so that at most 10% of honest claims are asked for
anything (live recording or review) and at most 2% go to a person; test numbers are reported
once. Two signal sets are compared: video signals only, and all signals.

Terms used in the report
  flagged               decision is not "approve" (asked for a live recording, or sent to a person)
  honest_friction_rate  honest claims flagged / honest claims (customers we bothered)
  honest_review_rate    honest claims sent to a person / honest claims. There is no rejection,
                        so this is the closest thing to a false accusation the system can make.
  fraud_approved_rate   fraudulent claims approved / fraudulent claims (money lost)
All numbers measure the method on our own simulator (see data.py), not real-world accuracy.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

from traceguard.refundguard.data import FRAUD_KINDS, FRAUD_RATE, generate
from traceguard.refundguard.scoring import ALL_SIGNALS, DECISIONS, Scorer
from traceguard.refundguard.signals import VIDEO

HONEST_FRICTION_CAP = 0.10
HONEST_REVIEW_CAP = 0.02
SIGNAL_SETS = {"video_only": VIDEO, "all_signals": ALL_SIGNALS}


def choose_thresholds(scores: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    honest = scores[y == 0]
    return (float(np.quantile(honest, 1 - HONEST_FRICTION_CAP)),
            float(np.quantile(honest, 1 - HONEST_REVIEW_CAP)))


def rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def metrics(decisions: list[str], scores: np.ndarray, y: np.ndarray, kinds: list[str],
            claims, t_review: float = 1.0) -> dict:
    d = np.array(decisions)
    flagged, review = d != "approve", d == "human_review"
    honest, fraud = y == 0, y == 1
    out = {
        "n": int(len(y)), "n_fraud": int(fraud.sum()),
        "auroc": round(float(roc_auc_score(y, scores)), 4),
        "auprc": round(float(average_precision_score(y, scores)), 4),
        "decisions_honest": dict(Counter(d[honest].tolist())),
        "decisions_fraud": dict(Counter(d[fraud].tolist())),
        "flagged_precision": rate(int((flagged & fraud).sum()), int(flagged.sum())),
        "flagged_recall": rate(int((flagged & fraud).sum()), int(fraud.sum())),
        "review_precision": rate(int((review & fraud).sum()), int(review.sum())),
        "review_recall": rate(int((review & fraud).sum()), int(fraud.sum())),
        "honest_friction_rate": rate(int((flagged & honest).sum()), int(honest.sum())),
        "honest_review_rate": rate(int((review & honest).sum()), int(honest.sum())),
        # people's attention caused by hard rules / live-capture policy, not by the score cap
        "honest_review_beyond_score_rate": rate(int((review & honest & (scores < t_review))
                                                    .sum()), int(honest.sum())),
        "fraud_approved_rate": rate(int((~flagged & fraud).sum()), int(fraud.sum())),
        "flagged_recall_by_kind": {},
        "missing_is_not_suspicious": {},
    }
    k = np.array(kinds)
    for kind in FRAUD_KINDS:
        m = k == kind
        out["flagged_recall_by_kind"][kind] = {"n": int(m.sum()),
                                               "recall": rate(int((flagged & m).sum()),
                                                              int(m.sum()))}
    for sig in ("c2pa_valid", "synthetic_score"):
        unknown = np.array([getattr(c, sig) is None for c in claims])
        out["missing_is_not_suspicious"][sig] = {
            "honest_friction_if_unknown": rate(int((flagged & honest & unknown).sum()),
                                               int((honest & unknown).sum())),
            "honest_friction_if_known": rate(int((flagged & honest & ~unknown).sum()),
                                             int((honest & ~unknown).sum()))}
    return out


def run(n: int = 6000, seed: int = 0, out_dir: Path = Path("results/refundguard")) -> dict:
    claims, y, kinds = generate(n, seed)
    a, b = int(0.6 * n), int(0.8 * n)
    tr, va, te = slice(0, a), slice(a, b), slice(b, n)
    report = {"what": "RefundGuard on SYNTHETIC claims from traceguard/refundguard/data.py; "
                      "measures the method under the simulator's assumptions, not real-world "
                      "accuracy",
              "n_claims": n, "seed": seed, "fraud_rate": FRAUD_RATE, "fraud_kinds": FRAUD_KINDS,
              "split": {"train": a, "val": b - a, "test": n - b},
              "caps_on_validation": {"honest_friction": HONEST_FRICTION_CAP,
                                     "honest_review": HONEST_REVIEW_CAP},
              "decisions_possible": list(DECISIONS), "signal_sets": {}}
    queue = []
    for name, sigs in SIGNAL_SETS.items():
        s = Scorer(signals=sigs).fit(claims[tr], y[tr])
        s.t_ask, s.t_review = choose_thresholds(s.score(claims[va]), y[va])
        test_claims = claims[te]
        results = [s.decide(c) for c in test_claims]
        scores = np.array([r["score"] for r in results])
        m = metrics([r["decision"] for r in results], scores, y[te], kinds[te], test_claims,
                    s.t_review)
        m["thresholds"] = {"ask": round(s.t_ask, 4), "review": round(s.t_review, 4)}
        m["coefficients"] = {nm: round(float(c), 3) for nm, c in zip(s.names, s.model.coef_[0],
                                                                       strict=True)}
        report["signal_sets"][name] = m
        if name == "all_signals":
            for r, c, label, kind in zip(results, test_claims, y[te], kinds[te], strict=True):
                if r["decision"] != "approve" or len(queue) < 15:
                    queue.append({**r, "claim": c.model_dump(), "simulated_truth": kind,
                                  "simulated_fraud": bool(label)})
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out_dir / "review_queue.json").write_text(json.dumps(
        {"provenance": "synthetic test claims scored by the all-signals RefundGuard "
                       "(traceguard.refundguard.evaluate); simulated_truth is the generator's "
                       "label, which a real reviewer would not see",
         "claims": queue[:80]}, indent=1), encoding="utf-8")
    (out_dir / "report.md").write_text(markdown(report), encoding="utf-8")
    return report


def markdown(r: dict) -> str:
    v, a = r["signal_sets"]["video_only"], r["signal_sets"]["all_signals"]
    rows = [("AUROC of the score", "auroc"), ("AUPRC of the score", "auprc"),
            ("Flagged precision", "flagged_precision"), ("Flagged recall", "flagged_recall"),
            ("Sent-to-person precision", "review_precision"),
            ("Sent-to-person recall", "review_recall"),
            ("Honest claims flagged (friction)", "honest_friction_rate"),
            ("Honest claims sent to a person", "honest_review_rate"),
            ("... of which by hard rules, not the score", "honest_review_beyond_score_rate"),
            ("Fraudulent claims approved", "fraud_approved_rate")]
    lines = ["# RefundGuard evaluation (synthetic claims)", "",
             f"**{r['what']}.** {r['n_claims']} generated claims, {r['fraud_rate']:.0%} fraud, "
             f"split {r['split']['train']}/{r['split']['val']}/{r['split']['test']} "
             "(train/validation/test). Thresholds were set on validation so that at most "
             f"{r['caps_on_validation']['honest_friction']:.0%} of honest claims are asked for "
             f"anything and at most {r['caps_on_validation']['honest_review']:.0%} go to a "
             "person. The only possible decisions are: " + ", ".join(r["decisions_possible"])
             + " (no rejection).", "",
             "| Test metric | Video signals only | All signals |", "|---|---|---|"]
    lines += [f"| {label} | {v[k]} | {a[k]} |" for label, k in rows]
    lines += ["", "Flagged recall by fraud kind (all signals vs video only):", ""]
    lines += [f"- {kind} (n={a['flagged_recall_by_kind'][kind]['n']} on test): "
              f"{a['flagged_recall_by_kind'][kind]['recall']} vs "
              f"{v['flagged_recall_by_kind'][kind]['recall']}" for kind in r["fraud_kinds"]]
    lines += ["", "Missing signals should not make honest customers look suspicious (all "
              "signals, honest friction when the signal is unknown vs known):", ""]
    lines += [f"- {sig}: {x['honest_friction_if_unknown']} vs {x['honest_friction_if_known']}"
              for sig, x in a["missing_is_not_suspicious"].items()]
    lines += ["", "\"Clean\" fraud is generated to look honest on every signal, so no scorer "
              "should catch it: its recall should match the honest friction rate, up to noise "
              "from its small count.", "",
              "The validation caps apply to the score. Hard rules (a re-used video, no delivery "
              "scan, a very high detector score on a live recording) send further claims to a "
              "person regardless of the score, which is why honest claims sent to a person can "
              "exceed the cap.", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=6000)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    print(markdown(run(a.n, a.seed)))


if __name__ == "__main__":
    main()
