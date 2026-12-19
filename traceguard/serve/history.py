"""Prediction history and reading the tail of a Kafka topic.

PredictionHistory keeps the last N predictions keyed by window_start (a window seen twice, e.g.
during a predictor failover, is stored once). GET /predict serves the newest and GET /history
the last N, oldest first.

read_tail() reads the last few messages of every partition of a topic with assign() (no
consumer group, no commits). The predictor uses it at startup to find the last window it
published and whether an incident is open (recover_state); the API role uses it to fill its
history before following the topic live.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from traceguard import kafka_io

log = logging.getLogger("traceguard.serve.history")


class PredictionHistory:
    def __init__(self, maxlen: int):
        self.maxlen = maxlen
        self._items: dict[int, dict] = {}
        self._lock = threading.Lock()

    def add(self, pred: dict) -> None:
        ws = int(pred["window_start"])
        with self._lock:
            self._items[ws] = pred
            while len(self._items) > self.maxlen:
                del self._items[min(self._items)]

    def latest(self) -> dict | None:
        with self._lock:
            return self._items[max(self._items)] if self._items else None

    def last(self, limit: int) -> list[dict]:
        """Up to `limit` newest predictions, oldest first."""
        with self._lock:
            keys = sorted(self._items)[-limit:] if limit > 0 else []
            return [self._items[k] for k in keys]

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


def decode_json(msg) -> dict:
    """The message value as a JSON object with a supported schema_version; ValueError if not."""
    raw = msg.value()
    if raw is None:
        raise ValueError("empty message value")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("message value is not a JSON object")
    if not kafka_io.is_supported_schema(value):
        raise ValueError(f"unsupported schema_version {value.get('schema_version')!r}")
    return value


def read_tail(consumer, topic: str, per_partition: int, timeout_s: float = 10.0,
              clock: Callable[[], float] = time.monotonic) -> list:
    """The last `per_partition` messages of each partition of `topic` (oldest first per
    partition). A missing topic gives []. Raises on broker errors (the caller decides)."""
    from confluent_kafka import TopicPartition

    md = consumer.list_topics(topic, timeout=timeout_s)
    meta = md.topics.get(topic)
    if meta is None or meta.error is not None or not meta.partitions:
        return []
    starts, ends = [], {}
    for p in sorted(meta.partitions):
        low, high = consumer.get_watermark_offsets(TopicPartition(topic, p), timeout=timeout_s)
        if high > low:
            starts.append(TopicPartition(topic, p, max(low, high - per_partition)))
            ends[p] = high
    if not starts:
        return []
    consumer.assign(starts)
    msgs, deadline = [], clock() + timeout_s
    while ends and clock() < deadline:
        m = consumer.poll(0.2)
        if m is None:
            continue
        if m.error():
            log.debug("error while reading %s tail: %s", topic, m.error())
            continue
        msgs.append(m)
        if m.offset() + 1 >= ends.get(m.partition(), 0):
            ends.pop(m.partition(), None)
    if ends:
        log.warning("topic tail incomplete before timeout",
                    extra={"topic": topic, "partitions_missing": sorted(ends)})
    return msgs


@dataclass
class Recovered:
    """What a new predictor owner learns from the output topics."""
    last_window: int | None = None  # newest window_start already published
    incident_id: str | None = None  # incident still open
    opened_at: int | None = None
    peak_ratio: float = 0.0
    clear: int = 0  # clear windows in a row since the last high-risk window


def decode_values(msgs) -> list[dict]:
    out = []
    for m in msgs:
        try:
            out.append(decode_json(m))
        except ValueError as e:  # includes json.JSONDecodeError
            log.warning("skipping unreadable message while recovering state",
                        extra={"topic": m.topic(), "offset": m.offset(), "error": str(e)[:200]})
    return out


def recover_state(risk_values: list[dict], alert_values: list[dict],
                  off_ratio: float = 0.5) -> Recovered:
    """Last published window and open-incident state from the tails of the risk/alert topics.

    An incident is open when its newest alert event is incident_opened. When no alert says so
    but the newest risk message names an incident, that incident is taken as open (its opened
    event may have expired from the topic)."""
    risks = []
    for v in risk_values:
        try:
            risks.append((int(v["timestamp"]), float(v.get("risk_ratio") or 0.0),
                          v.get("incident_id")))
        except (KeyError, TypeError, ValueError):
            continue
    risks.sort()
    out = Recovered(last_window=risks[-1][0] if risks else None)

    latest: dict[str, dict] = {}
    for ev in sorted((e for e in alert_values if e.get("incident_id")),
                     key=lambda e: int(e.get("window_start") or 0)):
        latest[ev["incident_id"]] = ev
    open_events = [e for e in latest.values() if e.get("type") == "incident_opened"]
    if open_events:
        ev = max(open_events, key=lambda e: int(e.get("window_start") or 0))
        out.incident_id, out.opened_at = ev["incident_id"], int(ev["window_start"])
        out.peak_ratio = float(ev.get("risk_ratio") or 0.0)
    elif risks and risks[-1][2] and risks[-1][2] not in latest:
        inc = risks[-1][2]
        out.incident_id = inc
        out.opened_at = min(ws for ws, _, i in risks if i == inc)
    if out.incident_id is None:
        return out
    since = [(ws, r) for ws, r, inc in risks if inc == out.incident_id]
    out.peak_ratio = max([out.peak_ratio] + [r for _, r in since])
    for _, r in reversed(since):
        if r >= off_ratio:
            break
        out.clear += 1
    return out
