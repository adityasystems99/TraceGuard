"""Export a trained Transformer into the self-contained serving bundle.

Picks the seed with the best validation PR-AUC (unless --seed is given), so the choice never
looks at test data. Usage:
    python scripts/export_bundle.py --run full [--model transformer] [--out deploy/model/bundle.pt]
"""

import argparse
import json
import sys
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from traceguard.data import dataset  # noqa: E402
from traceguard.models.neural import CallGraphTransformer  # noqa: E402
from traceguard.serve.predictor import export_bundle  # noqa: E402


def best_seed(run: str, model: str) -> int:
    files = sorted(Path("results", run).glob(f"{model}_s[0-9]*.json"))
    if not files:
        raise SystemExit(f"no results for {model} in results/{run}")
    res = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    best = max(res, key=lambda r: r["val"]["pr_auc"] if r["val"]["pr_auc"] is not None else -1)
    return int(best["seed"])


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--run", default="full")
    p.add_argument("--model", default="transformer",
                   choices=["transformer", "transformer_nopretrain", "transformer_nograph"])
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--out", default="deploy/model/bundle.pt")
    a = p.parse_args()

    seed = a.seed if a.seed is not None else best_seed(a.run, a.model)
    ds = dataset.load(Path("data", a.run))
    ckpt = torch.load(Path("models", a.run, f"{a.model}_s{seed}.pt"), weights_only=False)
    _, N, F = ds["X"].shape
    model = CallGraphTransformer(N, F, int(ds["config"]["lookback"]),
                                 torch.from_numpy(ds["adj"]),
                                 use_graph=(a.model != "transformer_nograph"))
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    name = f"{a.model}_s{seed} ({a.run} run)"
    export_bundle(Path(a.out), model, ds, ckpt["threshold"], name)
    size_kb = Path(a.out).stat().st_size / 1024
    print(f"exported {name} threshold={ckpt['threshold']:.3f} -> {a.out} ({size_kb:.0f} KiB)")


if __name__ == "__main__":
    main()
