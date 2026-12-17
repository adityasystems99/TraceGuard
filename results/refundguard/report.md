# RefundGuard evaluation (synthetic claims)

**RefundGuard on SYNTHETIC claims from traceguard/refundguard/data.py; measures the method under the simulator's assumptions, not real-world accuracy.** 6000 generated claims, 10% fraud, split 3600/1200/1200 (train/validation/test). Thresholds were set on validation so that at most 10% of honest claims are asked for anything and at most 2% go to a person. The only possible decisions are: approve, request_live_recording, human_review (no rejection).

| Test metric | Video signals only | All signals |
|---|---|---|
| AUROC of the score | 0.7787 | 0.9024 |
| AUPRC of the score | 0.4951 | 0.7507 |
| Flagged precision | 0.3462 | 0.4731 |
| Flagged recall | 0.578 | 0.8073 |
| Sent-to-person precision | 0.6129 | 0.6777 |
| Sent-to-person recall | 0.5229 | 0.7523 |
| Honest claims flagged (friction) | 0.1091 | 0.0898 |
| Honest claims sent to a person | 0.033 | 0.0357 |
| ... of which by hard rules, not the score | 0.0147 | 0.0211 |
| Fraudulent claims approved | 0.422 | 0.1927 |

Flagged recall by fraud kind (all signals vs video only):

- reused_video (n=29 on test): 1.0 vs 1.0
- synthetic_video (n=32 on test): 0.7812 vs 0.8438
- serial_claimer (n=30 on test): 1.0 vs 0.1667
- clean (n=18 on test): 0.2222 vs 0.1111

Missing signals should not make honest customers look suspicious (all signals, honest friction when the signal is unknown vs known):

- c2pa_valid: 0.0785 vs 0.1111
- synthetic_score: 0.0106 vs 0.1064

"Clean" fraud is generated to look honest on every signal, so no scorer should catch it: its recall should match the honest friction rate, up to noise from its small count.

The validation caps apply to the score. Hard rules (a re-used video, no delivery scan, a very high detector score on a live recording) send further claims to a person regardless of the score, which is why honest claims sent to a person can exceed the cap.
