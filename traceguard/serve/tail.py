"""Read TraceGuard's output topics and print one JSON line per message.

Usage: python -m traceguard.serve.tail [--topics traceguard.alerts,traceguard.risk]
                                       [--from-start] [--seconds 600] [--out file.jsonl]

Each line is {"topic", "key", "received_at", "value"}. Used by the live checks (does an alert
reach traceguard.alerts before the SLO incident?) and handy for debugging.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootstrap", default="localhost:29092")
    ap.add_argument("--topics", default="traceguard.alerts,traceguard.risk")
    ap.add_argument("--from-start", action="store_true")
    ap.add_argument("--seconds", type=float, default=0, help="stop after this long (0 = never)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    from confluent_kafka import Consumer

    c = Consumer({"bootstrap.servers": a.bootstrap, "group.id": f"tg-tail-{uuid.uuid4().hex[:8]}",
                  "auto.offset.reset": "earliest" if a.from_start else "latest",
                  "enable.auto.commit": False})
    c.subscribe(a.topics.split(","))
    out = open(a.out, "a", encoding="utf-8") if a.out else sys.stdout
    t_end = time.time() + a.seconds if a.seconds else float("inf")
    try:
        while time.time() < t_end:
            msg = c.poll(0.5)
            if msg is None or msg.error():
                continue
            line = {"topic": msg.topic(), "key": (msg.key() or b"").decode(),
                    "received_at": time.time(), "value": json.loads(msg.value())}
            out.write(json.dumps(line) + "\n")
            out.flush()
    except KeyboardInterrupt:
        pass
    finally:
        c.close()
        if out is not sys.stdout:
            out.close()


if __name__ == "__main__":
    main()
