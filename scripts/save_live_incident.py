"""Save an incident from the running agent service into results/live/ (evidence for docs/UI).

Adds the postmortem (if the incident is resolved) and the fault the demo injected, taken from
the demo's own summary file, so a reader can check the agent's root cause against it.

Usage: python scripts/save_live_incident.py INCIDENT_ID results/demo/<stamp>.json OUT.json
       [--agent http://localhost:8001]
"""

import argparse
import json
from pathlib import Path

import httpx


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("incident")
    ap.add_argument("demo", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--agent", default="http://localhost:8001")
    a = ap.parse_args()
    inc = httpx.get(f"{a.agent}/incidents/{a.incident}", timeout=10).raise_for_status().json()
    if inc["status"] == "resolved":
        inc["postmortem"] = httpx.get(f"{a.agent}/incidents/{a.incident}/postmortem",
                                      timeout=10).raise_for_status().text
    demo = json.loads(a.demo.read_text(encoding="utf-8"))["summary"]
    inc["injected"] = {"fault": demo["fault"], "target": demo["target"],
                       "demo_summary": str(a.demo)}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(inc, indent=1), encoding="utf-8")
    root = (inc.get("brief") or {}).get("likely_root_cause", {}).get("service")
    print(f"saved {a.out}: agent root cause {root}, injected {demo['target']}")


if __name__ == "__main__":
    main()
