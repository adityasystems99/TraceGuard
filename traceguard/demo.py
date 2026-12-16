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


def summarize(timeline: list[dict], fault_start: float | None, window_s: int = 10,
              min_incident_windows: int = 2) -> dict:
    """When did TraceGuard warn, relative to the first SLO breach after the fault started?

    Only windows that end after the fault started count (an alert on pre-fault traffic is not
    a warning about this fault). The breach is the start of the first SLO *incident*, defined as
    in the dataset: at least `min_incident_windows` consecutive breaching windows (a one-window
    p99 blip is not an incident). The first single breaching window is reported too.
    Three answers, from most to least generous:
      first_alert: any alerting window before the breach (can be a one-window flicker);
      sustained:   the start of the alert run that stays on, without a gap, until the breach;
      confident:   the first window with probability >= 0.5.
    """
    if fault_start is None:
        return {}
    tl = sorted((p for p in timeline if p["window_start"] + window_s > fault_start),
                key=lambda p: p["window_start"])
    any_breach = next((p["window_start"] for p in tl if p["slo_breach_now"]), None)
    breach = None
    for i in range(len(tl)):
        run = tl[i:i + min_incident_windows]
        if (len(run) == min_incident_windows and all(p["slo_breach_now"] for p in run)
                and run[-1]["window_start"] - run[0]["window_start"]
                == (min_incident_windows - 1) * window_s):
            breach = run[0]["window_start"]
            break
    out: dict = {"first_breach_window": breach, "first_single_breach_window": any_breach}
    if breach is None:
        return out
    before = [p for p in tl if p["window_start"] < breach]
    first = next((p["window_start"] for p in before if p["alert"]), None)
    sustained = None
    for p in reversed(before):  # walk back from the breach while the alert stays on
        if not p["alert"]:
            break
        sustained = p["window_start"]
    confident = next((p["window_start"] for p in before if p["failure_probability"] >= 0.5),
                     None)
    for name, w in (("first_alert", first), ("sustained_alert", sustained),
                    ("confident_alert", confident)):
        out[f"{name}_window"] = w
        out[f"{name}_lead_s"] = breach - w if w is not None else None
    return out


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
                after_start = fault_start is not None and w + 10 > fault_start
                if pred["alert"] and first_alert is None and after_start:
                    first_alert = w
                    tag.append("FIRST ALERT")
                if pred["slo_breach_now"] and first_breach is None and after_start:
                    first_breach = w
                    tag.append("FIRST BREACHING WINDOW")
                print(f"  window {w}  p(fail)={pred['failure_probability']:.2f} "
                      f"alert={int(pred['alert'])} p99={pred['frontend_p99_ms']:.0f}ms "
                      f"err={pred['frontend_error_rate']:.2f} breach={int(pred['slo_breach_now'])}"
                      f"  {' '.join(tag)}", flush=True)
            time.sleep(2)
    finally:
        cleanup_all()

    summary = {"fault": a.fault, "target": a.target, "fault_start": fault_start,
               "fault_end": fault_end, **summarize(timeline, fault_start)}
    (out_dir / f"{stamp}.json").write_text(json.dumps(
        {"summary": summary, "timeline": timeline}, indent=2), encoding="utf-8")
    print("\n=== demo summary ===")
    print(json.dumps(summary, indent=2))
    lead = summary.get("sustained_alert_lead_s")
    if summary.get("first_breach_window") is None:
        print("The SLO was not breached during this run.")
    elif lead:
        print(f"TraceGuard's alert was on continuously for {lead} s before the SLO breach "
              f"(confident p>=0.5: {summary.get('confident_alert_lead_s')} s before).")
    else:
        print("No early warning this time (no alert held until the breach).")


if __name__ == "__main__":
    main()
