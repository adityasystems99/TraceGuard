"""Collection orchestrator: runs the span consumer and a randomized fault schedule together.

The schedule alternates normal periods (4-8 min) with fault episodes. Rules:
- Only SEEN fault types are used during the first `unseen_after` fraction of the run, so the
  held-out (UNSEEN) fault types can never leak into the training period.
- About a third of episodes stop the ramp early. Those faults may never breach the SLO,
  so the model has to learn "is this going to break?", not just "is a fault active?".
- Before each episode we wait until every deployment is ready again (clean recovery).

Usage:
  python -m traceguard.collect.run_collection --hours 0.5 --run short
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
from pathlib import Path

from traceguard.faults.injector import (
    FAULTS,
    SEEN_TYPES,
    TARGETS,
    UNSEEN_TYPES,
    cleanup_all,
    kubectl,
    run_episode,
)


def plan_episode(rng: random.Random, progress: float, unseen_after: float,
                 cycle_index: int | None = None) -> dict:
    """Pick the next fault type, target, number of stages and hold time.

    With cycle_index (short runs), fault types rotate in a fixed order so every type appears:
    seen types before the unseen cutoff, then unseen and seen alternately."""
    if cycle_index is not None:
        pool = SEEN_TYPES if progress < unseen_after else [
            x for pair in zip(UNSEEN_TYPES, SEEN_TYPES, strict=False) for x in pair]
        fault = pool[cycle_index % len(pool)]
    elif progress >= unseen_after and rng.random() < 0.5:
        fault = rng.choice(UNSEEN_TYPES)
    else:
        fault = rng.choice(SEEN_TYPES)
    n = len(FAULTS[fault].stages)
    stages = n if rng.random() > 0.33 else rng.randint(max(1, n // 2 - 1), max(1, n - 2))
    return {"fault": fault, "target": rng.choice(TARGETS), "stages": stages,
            "hold": rng.choice([0, 30, 60])}


def wait_until_healthy(timeout_s: int = 300) -> bool:
    try:
        kubectl(["wait", "--for=condition=Available", "deployment", "--all", "-n", "default",
                 f"--timeout={timeout_s}s"])
        return True
    except RuntimeError as e:
        print("cluster not healthy:", e, flush=True)
        return False


def start_consumer(out: Path, log: Path) -> subprocess.Popen:
    f = log.open("a")
    return subprocess.Popen([sys.executable, "-m", "traceguard.collect.consumer", "--out", str(out),
                             "--flush-every", "6"],
                            stdout=f, stderr=subprocess.STDOUT)


class RunClock:
    """Wall clock that notices system suspends (laptop sleep) and leaves them out of the run.

    Sleeps in short chunks. If one chunk takes much longer than asked, the machine was
    suspended: the lost time is logged and excluded, so the run still collects its full
    duration of real data."""

    def __init__(self):
        self.started = time.time()
        self.lost = 0.0
        self.suspends: list[dict] = []

    def elapsed(self) -> float:
        return time.time() - self.started - self.lost

    def sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            t0 = time.time()
            time.sleep(min(5.0, left))
            jump = time.time() - t0 - min(5.0, left)
            if jump > 30:
                self.lost += jump
                self.suspends.append({"at": t0, "lost_s": round(jump)})
                print(f"{time.strftime('%H:%M:%S')} SUSPEND detected: {jump:.0f}s lost "
                      "(excluded from run time)", flush=True)
                end += jump  # time.monotonic may or may not include suspend; be safe


def keep_awake() -> None:
    """Ask Windows not to sleep while this process runs (no admin needed).
    Modern Standby (S0ix) laptops enter standby when the display times out, so the
    display flag is needed too. Closing the lid or choosing Sleep still suspends."""
    if sys.platform == "win32":
        import ctypes

        es_continuous, es_system, es_display = 0x80000000, 0x00000001, 0x00000002
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | es_system | es_display)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--hours", type=float, required=True)
    p.add_argument("--run", default="full")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--unseen-after", type=float, default=0.7)
    p.add_argument("--gap-min", type=int, default=240)
    p.add_argument("--gap-max", type=int, default=480)
    p.add_argument("--cycle", action="store_true", help="rotate fault types (short runs)")
    a = p.parse_args()

    run_dir = Path("data") / a.run
    run_dir.mkdir(parents=True, exist_ok=True)
    fault_log = run_dir / "faults.jsonl"
    consumer_log = Path("logs") / f"{a.run}-consumer.log"
    consumer_log.parent.mkdir(exist_ok=True)
    rng = random.Random(a.seed)
    duration = a.hours * 3600
    keep_awake()
    clock = RunClock()
    meta = {"run": a.run, "hours": a.hours, "seed": a.seed, "unseen_after": a.unseen_after,
            "seen": SEEN_TYPES, "unseen": UNSEEN_TYPES, "start": clock.started}
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    cleanup_all()
    consumer = start_consumer(run_dir / "windows", consumer_log)
    print(f"run {a.run}: {a.hours} h, consumer pid {consumer.pid}", flush=True)
    episode = 0
    cycle_pos = {"early": 0, "late": 0}  # rotation position before / after the unseen cutoff
    try:
        while clock.elapsed() < duration:
            gap = rng.randint(a.gap_min, a.gap_max)
            clock.sleep(min(gap, max(0, duration - clock.elapsed())))
            if clock.elapsed() >= duration - 120:
                break
            if consumer.poll() is not None:
                print("consumer died; restarting", flush=True)
                consumer = start_consumer(run_dir / "windows", consumer_log)
            if not wait_until_healthy():
                continue
            progress = clock.elapsed() / duration
            phase = "late" if progress >= a.unseen_after else "early"
            ep = plan_episode(rng, progress, a.unseen_after,
                              cycle_index=cycle_pos[phase] if a.cycle else None)
            cycle_pos[phase] += 1
            episode += 1
            ep_id = f"{a.run}{episode:03d}"
            print(f"{time.strftime('%H:%M:%S')} episode {ep_id}: {ep}", flush=True)
            try:
                run_episode(ep["fault"], ep["target"], ep_id, fault_log,
                            max_stages=ep["stages"], hold_seconds=ep["hold"],
                            sleep=clock.sleep)
            except RuntimeError as e:
                print(f"episode {ep_id} failed: {e}", flush=True)
                cleanup_all()
        clock.sleep(60)  # let the last windows finish
    finally:
        cleanup_all()
        consumer.terminate()
        try:
            consumer.wait(timeout=30)
        except subprocess.TimeoutExpired:
            consumer.kill()
        meta["end"] = time.time()
        meta["episodes"] = episode
        meta["suspends"] = clock.suspends
        (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(f"done: {episode} episodes", flush=True)


if __name__ == "__main__":
    main()
