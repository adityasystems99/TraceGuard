"""Fault injector built on Chaos Mesh custom resources, applied with kubectl.

Every fault *ramps*: it moves through stages of growing severity (for example 25 ms -> 400 ms
of network delay). Real incidents often degrade gradually, and a ramp gives a model a chance
to see trouble coming before the SLO actually breaks. `pod-failure` is the exception: it is
abrupt on purpose, to show where early warning is impossible.

Every stage is written to a ground-truth JSONL log with wall-clock start and end times.

Usage (one fault, for testing):
  python -m traceguard.faults.injector --type net-delay --target productcatalogservice
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

KUBE_CONTEXT = "kind-traceguard"
NAMESPACE = "default"
LABEL = {"traceguard": "fault"}


@dataclass(frozen=True)
class FaultType:
    name: str
    kind: str              # Chaos Mesh resource kind
    stages: list[dict]     # one dict of parameters per severity stage
    stage_seconds: int     # how long each stage lasts


# Seen fault types are used in train/val/test. Unseen ones only appear in the held-out test set.
FAULTS: dict[str, FaultType] = {
    "net-delay": FaultType("net-delay", "NetworkChaos",
                           [{"latency": f"{ms}ms"} for ms in (5, 10, 20, 40, 80, 160, 320)], 40),
    "cpu-stress": FaultType("cpu-stress", "StressChaos",
                            [{"workers": w, "load": ld}
                             for w, ld in ((1, 50), (2, 80), (4, 100), (6, 100), (8, 100))], 50),
    "pod-failure": FaultType("pod-failure", "PodChaos", [{}], 75),
    # --- unseen (held out) ---
    "net-loss": FaultType("net-loss", "NetworkChaos",
                          [{"loss": str(p)} for p in (5, 10, 20, 35, 50, 70)], 45),
    "mem-stress": FaultType("mem-stress", "StressChaos",
                            [{"size": f"{mb}MB"} for mb in (32, 64, 96, 128, 192)], 50),
}
SEEN_TYPES = ["net-delay", "cpu-stress", "pod-failure"]
UNSEEN_TYPES = ["net-loss", "mem-stress"]
TARGETS = ["productcatalogservice", "currencyservice", "cartservice", "recommendationservice",
           "checkoutservice", "shippingservice", "frontend"]


def build_manifest(fault: FaultType, stage: int, target: str, name: str) -> dict:
    """Return the Chaos Mesh manifest for one stage of a fault on one target service."""
    p = fault.stages[stage]
    selector = {"namespaces": [NAMESPACE], "labelSelectors": {"app": target}}
    spec: dict = {"mode": "all", "selector": selector}
    if fault.name == "net-delay":
        spec |= {"action": "delay", "direction": "to",
                 "delay": {"latency": p["latency"], "jitter": "5ms", "correlation": "0"}}
    elif fault.name == "net-loss":
        spec |= {"action": "loss", "direction": "to",
                 "loss": {"loss": p["loss"], "correlation": "0"}}
    elif fault.name == "cpu-stress":
        spec |= {"stressors": {"cpu": {"workers": p["workers"], "load": p["load"]}}}
    elif fault.name == "mem-stress":
        spec |= {"stressors": {"memory": {"workers": 1, "size": p["size"]}}}
    elif fault.name == "pod-failure":
        spec |= {"action": "pod-failure", "mode": "all", "duration": f"{fault.stage_seconds}s"}
    else:
        raise ValueError(f"unknown fault {fault.name}")
    return {"apiVersion": "chaos-mesh.org/v1alpha1", "kind": fault.kind,
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": LABEL}, "spec": spec}


def kubectl(args: list[str], stdin: str | None = None) -> str:
    r = subprocess.run(["kubectl", "--context", KUBE_CONTEXT, *args], input=stdin,
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def apply(manifest: dict) -> None:
    kubectl(["apply", "-f", "-"], stdin=yaml.safe_dump(manifest))


def delete(kind: str, name: str) -> None:
    kubectl(["delete", kind.lower(), name, "-n", NAMESPACE, "--ignore-not-found", "--wait=false"])


def cleanup_all() -> None:
    """Remove every TraceGuard chaos object (safe to call any time)."""
    for kind in ("networkchaos", "stresschaos", "podchaos"):
        kubectl(["delete", kind, "-n", NAMESPACE, "-l", "traceguard=fault", "--ignore-not-found"])


def log_event(log_path: Path, record: dict) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as f:
        f.write(json.dumps(record) + "\n")


def run_episode(fault_name: str, target: str, episode_id: str, log_path: Path,
                max_stages: int | None = None, hold_seconds: int = 0,
                sleep=time.sleep) -> None:
    """Inject one ramping fault episode, logging each stage. Always cleans up."""
    fault = FAULTS[fault_name]
    n_stages = len(fault.stages) if max_stages is None else min(max_stages, len(fault.stages))
    ep_start = time.time()
    log_event(log_path, {"event": "episode_start", "episode": episode_id, "fault": fault_name,
                         "target": target, "t": ep_start})
    current: str | None = None
    try:
        for i in range(n_stages):
            name = f"tg-{episode_id}-s{i}"
            if current:
                delete(fault.kind, current)
            apply(build_manifest(fault, i, target, name))
            current = name
            t0 = time.time()
            stage_len = fault.stage_seconds + (hold_seconds if i == n_stages - 1 else 0)
            sleep(stage_len)
            log_event(log_path, {"event": "stage", "episode": episode_id, "fault": fault_name,
                                 "target": target, "stage": i, "params": fault.stages[i],
                                 "start": t0, "end": time.time()})
    finally:
        if current:
            delete(fault.kind, current)
        log_event(log_path, {"event": "episode_end", "episode": episode_id, "fault": fault_name,
                             "target": target, "start": ep_start, "end": time.time()})


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--type", choices=sorted(FAULTS), required=False)
    p.add_argument("--target", default="productcatalogservice")
    p.add_argument("--stages", type=int, default=None)
    p.add_argument("--log", type=Path, default=Path("data/faults-manual.jsonl"))
    p.add_argument("--cleanup", action="store_true")
    a = p.parse_args()
    if a.cleanup:
        cleanup_all()
        return
    run_episode(a.type, a.target, f"manual{int(time.time())}", a.log, max_stages=a.stages)


if __name__ == "__main__":
    main()
