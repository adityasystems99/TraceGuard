"""Compare root-cause ranking rules against the fault log (top-1 / top-3).

For every SLO incident caused by a logged fault, rank services on the last window *before*
the breach (what an on-call engineer sees at warning time) and check whether the injected
target is ranked 1st / in the top 3. Model-independent: it scores the ranking rule only.
The rule is CHOSEN on the dev period (train + val); test and unseen-fault numbers are
reported for every rule and never used to choose.
"""

from __future__ import annotations

import numpy as np

from traceguard.evaluation import incident_starts
from traceguard.rootcause import rank_suspects, rank_suspects_path


def score(ds, rank, region: np.ndarray, faults: set[str]) -> dict:
    targets = [e["target"] for e in ds["episodes"]]
    ftypes = [e["fault"] for e in ds["episodes"]]
    top1 = top3 = n = 0
    per_fault: dict[str, list[int]] = {}
    for s in incident_starts(ds["failing"]):
        k = int(ds["ep_idx"][s])
        if s == 0 or k < 0 or not region[s] or not ds["present"][s - 1] or ftypes[k] not in faults:
            continue
        ranked = [r["service"] for r in rank(ds["X"][s - 1])]
        hit1, hit3 = ranked[0] == targets[k], targets[k] in ranked
        n += 1
        top1 += hit1
        top3 += hit3
        per_fault.setdefault(ftypes[k], [0, 0, 0])
        per_fault[ftypes[k]][0] += 1
        per_fault[ftypes[k]][1] += hit1
        per_fault[ftypes[k]][2] += hit3
    return {"n": n, "top1": top1 / n if n else None, "top3": top3 / n if n else None,
            "per_fault": {f: {"n": v[0], "top1": v[1] / v[0], "top3": v[2] / v[0]}
                          for f, v in sorted(per_fault.items())}}


def compare_rules(ds: dict) -> dict:
    r = ds["split_ranges"]  # time ranges (the masks only cover eligible sample windows)
    seen, unseen = set(ds["seen"]), set(ds["unseen"])
    regions = {"dev (train+val)": (r["train"] | r["val"], seen),
               "test (seen faults)": (r["test"], seen),
               "test_unseen": (r["test"], unseen)}
    adj = np.asarray(ds["adj"])
    rules = {"z-score": lambda x: rank_suspects(x, k=3),
             "z-score+abnormal-callee": lambda x: rank_suspects(x, k=3, adj=adj),
             "call-path": lambda x: rank_suspects_path(x, adj, k=3)}
    out = {"method": "rank services on the last window before each fault-caused SLO "
                     "incident; compare with the fault log's target",
           "chance_top1": 1 / len(ds["services"]),
           "descriptions": {
               "z-score": "most abnormal downstream service (robust z of latency/error)",
               "z-score+abnormal-callee": "z-score, but an abnormal service with an abnormal "
                                          "callee moves behind those whose callees look normal",
               "call-path": "common slow caller first, else follow the blame down the call "
                            "graph to the deepest elevated service (rootcause.rank_suspects_path)"},
           "rules": {}}
    for name, rank in rules.items():
        out["rules"][name] = {reg: score(ds, rank, mask, f) for reg, (mask, f) in regions.items()}
    dev = {name: v["dev (train+val)"]["top1"] or 0 for name, v in out["rules"].items()}
    out["chosen_on_dev"] = max(dev, key=dev.get)
    return out
