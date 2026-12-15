"""Live demo: inject a ramping fault and record when TraceGuard alerts vs when the SLO breaks.

Runs the fault in a background thread while polling the live API every 2 s. Writes a timeline
and summary to results/demo/<timestamp>.json. Watch it live in Grafana:
http://localhost:3000/d/traceguard

Usage: python -m traceguard.demo [--fault net-delay] [--target productcatalogservice]
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path

import httpx

from traceguard.faults.injector import FAULTS, cleanup_all, run_episode


def wait_ready(api: str, timeout_s: int = 600) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            r = httpx.get(f"{api}/predict", timeout=5)
            if r.status_code == 200:
                return r.json()
            print(f"  warming up: {r.json().get('detail')}", flush=True)
        except httpx.HTTPError as e:
            print(f"  API not reachable yet: {e}", flush=True)
        time.sleep(10)
    raise SystemExit("API never produced a prediction; is `make up` finished and traffic flowing?")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--api", default="http://localhost:8000")
    p.add_argument("--fault", default="net-delay", choices=sorted(FAULTS))
    p.add_argument("--target", default="productcatalogservice")
    p.add_argument("--baseline-s", type=int, default=60)
    p.add_argument("--after-s", type=int, default=120)
    a = p.parse_args()

    print("waiting for live predictions...", flush=True)
    wait_ready(a.api)
    out_dir = Path("results/demo")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    fault_log = out_dir / f"{stamp}-faults.jsonl"
    timeline, seen = [], set()
    first_alert = first_breach = None
    fault_start = fault_end = None
    done = threading.Event()

    def inject():
        nonlocal fault_start, fault_end
        fault_start = time.time()
        try:
            run_episode(a.fault, a.target, f"demo{stamp.replace('-', '')}", fault_log)
        finally:
            fault_end = time.time()
            done.set()

    print(f"recording {a.baseline_s}s of normal behaviour...", flush=True)
    t_begin = time.time()
    injector = None
    try:
        while True:
            now = time.time()
            if injector is None and now - t_begin >= a.baseline_s:
                print(f">>> injecting {a.fault} on {a.target} (ramping)", flush=True)
                injector = threading.Thread(target=inject, daemon=True)
                injector.start()
            if done.is_set() and fault_end and now - fault_end > a.after_s:
                break
            try:
                pred = httpx.get(f"{a.api}/predict", timeout=5).json()
            except httpx.HTTPError:
                time.sleep(2)
                continue
            w = pred["window_start"]
            if w not in seen:
                seen.add(w)
                timeline.append(pred)
                tag = []
                if pred["alert"] and first_alert is None and fault_start:
                    first_alert = w
                    tag.append("FIRST ALERT")
                if pred["slo_breach_now"] and first_breach is None and fault_start:
                    first_breach = w
                    tag.append("FIRST SLO BREACH")
                print(f"  window {w}  p(fail)={pred['failure_probability']:.2f} "
                      f"alert={int(pred['alert'])} p99={pred['frontend_p99_ms']:.0f}ms "
                      f"err={pred['frontend_error_rate']:.2f} breach={int(pred['slo_breach_now'])}"
                      f"  {' '.join(tag)}", flush=True)
            time.sleep(2)
    finally:
        cleanup_all()

    summary = {"fault": a.fault, "target": a.target, "fault_start": fault_start,
               "fault_end": fault_end, "first_alert_window": first_alert,
               "first_breach_window": first_breach}
    if first_alert and first_breach:
        summary["warning_lead_s"] = first_breach - first_alert
    (out_dir / f"{stamp}.json").write_text(json.dumps(
        {"summary": summary, "timeline": timeline}, indent=2), encoding="utf-8")
    print("\n=== demo summary ===")
    print(json.dumps(summary, indent=2))
    if first_alert and first_breach and first_alert < first_breach:
        print(f"TraceGuard alerted {first_breach - first_alert} s BEFORE the SLO breach.")
    elif first_breach is None:
        print("The SLO was not breached during this run.")
    else:
        print("No early warning this time (alert came at or after the breach).")


if __name__ == "__main__":
    main()
