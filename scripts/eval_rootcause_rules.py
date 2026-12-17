"""Compare root-cause ranking rules; writes results/<run>/rootcause_rules.json.

The logic lives in traceguard/rootcause_eval.py (also used by `make eval`).
Usage: python scripts/eval_rootcause_rules.py [--run full]
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from traceguard.data import dataset as D  # noqa: E402
from traceguard.rootcause_eval import compare_rules  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="full")
    a = ap.parse_args()
    out = compare_rules(D.load(Path("data") / a.run))
    path = Path("results") / a.run / "rootcause_rules.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
