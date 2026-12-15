"""Kafka consumer: OTLP spans -> 10 s window aggregates -> Parquet files.

Usage:
  python -m traceguard.collect.consumer --peek 1000          # decode N spans and print a summary
  python -m traceguard.collect.consumer --out data/raw/run1  # aggregate until stopped
"""

from __future__ import annotations

import argparse
import signal
import time
from collections import Counter
from pathlib import Path

import pandas as pd
from confluent_kafka import Consumer, KafkaError

from traceguard.collect.otlp import decode_traces
from traceguard.collect.windows import WindowAggregator

DEFAULT_BOOTSTRAP = "localhost:29092"
TOPIC = "otlp_spans"


def make_consumer(bootstrap: str, group: str, from_beginning: bool = False) -> Consumer:
    c = Consumer({
        "bootstrap.servers": bootstrap,
        "group.id": group,
        "auto.offset.reset": "earliest" if from_beginning else "latest",
        "enable.auto.commit": True,
        "fetch.max.bytes": 52428800,
        "max.partition.fetch.bytes": 10485760,
    })
    c.subscribe([TOPIC])
    return c


def windows_to_rows(windows: list[dict]) -> list[dict]:
    """Flatten window dicts into long-format rows: one row per (window, service-or-edge)."""
    rows = []
    for w in windows:
        for kind, group in (("svc", w["services"]), ("edge", w["edges"])):
            for name, stats in group.items():
                row = {"window_start": w["window_start"], "kind": kind, "name": name}
                rows.append(row | stats)
    return rows


def peek(bootstrap: str, n: int, timeout_s: float = 120) -> None:
    c = make_consumer(bootstrap, group=f"tg-peek-{int(time.time())}")
    services: Counter = Counter()
    kinds: Counter = Counter()
    errors = 0
    total = 0
    deadline = time.time() + timeout_s
    while total < n and time.time() < deadline:
        msg = c.poll(1.0)
        if msg is None or msg.error():
            continue
        for s in decode_traces(msg.value()):
            services[s.service] += 1
            kinds[s.kind] += 1
            errors += s.is_error
            total += 1
    c.close()
    print(f"decoded {total} spans, {errors} errors")
    print("by service:", dict(services.most_common()))
    print("by kind:", dict(kinds))


def run(bootstrap: str, out: Path, window_s: int, flush_every: int, max_minutes: float | None):
    out.mkdir(parents=True, exist_ok=True)
    # a fresh group per process: always start at the live end of the topic, never replay
    c = make_consumer(bootstrap, group=f"tg-collect-{out.parent.name}-{int(time.time())}")
    agg = WindowAggregator(window_s=window_s)
    buffer: list[dict] = []
    part = len(list(out.glob("part-*.parquet")))
    stop = {"flag": False}
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    started = time.time()
    last_pop = 0.0
    n_spans = 0
    caught_up = False

    def flush():
        nonlocal part, buffer
        if buffer:
            pd.DataFrame(windows_to_rows(buffer)).to_parquet(out / f"part-{part:05d}.parquet")
            part += 1
            buffer = []

    while not stop["flag"]:
        if max_minutes and time.time() - started > max_minutes * 60:
            break
        msg = c.poll(0.5)
        caught_up = msg is None or (msg.error() is not None
                                    and msg.error().code() == KafkaError._PARTITION_EOF)
        if msg is not None:
            if msg.error():
                if msg.error().code() != KafkaError._PARTITION_EOF:
                    print("kafka error:", msg.error(), flush=True)
            else:
                spans = decode_traces(msg.value())
                n_spans += len(spans)
                agg.add(spans)
        now = time.time()
        if now - last_pop >= 2:
            last_pop = now
            ready = agg.pop_ready(agg.clock(int(now * 1e9), caught_up))
            buffer.extend(ready)
            for w in ready:
                fe = w["services"].get("frontend", {})
                print(f"window {w['window_start']} spans_total={n_spans} "
                      f"frontend n={fe.get('count', 0)} p95={fe.get('p95_ms', 0):.0f}ms "
                      f"err={fe.get('error_rate', 0):.3f} late_dropped={agg.dropped_late}",
                      flush=True)
            if len(buffer) >= flush_every:
                flush()
    flush()
    c.close()
    print(f"stopped; {n_spans} spans consumed", flush=True)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--bootstrap", default=DEFAULT_BOOTSTRAP)
    p.add_argument("--peek", type=int, default=0)
    p.add_argument("--out", type=Path, default=Path("data/raw/run"))
    p.add_argument("--window-s", type=int, default=10)
    p.add_argument("--flush-every", type=int, default=30)
    p.add_argument("--max-minutes", type=float, default=None)
    a = p.parse_args()
    if a.peek:
        peek(a.bootstrap, a.peek)
    else:
        run(a.bootstrap, a.out, a.window_s, a.flush_every, a.max_minutes)


if __name__ == "__main__":
    main()
