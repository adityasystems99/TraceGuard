"""Turn a stream of spans into fixed-size time windows of per-service and per-edge statistics.

- Service stats ("svc") come from SERVER spans: how long a service took to answer.
- Edge stats ("edge", caller->callee) come from CLIENT spans: what the caller saw, network
  included. The callee is read from the gRPC method name (hipstershop.CartService/GetCart ->
  cartservice). This also covers services that emit no spans themselves (cart, shipping, ad).
- Health checks and the collector's own export calls are ignored (they are not user traffic).
- Windows are emitted contiguously, so a window with no traffic (a full outage) still appears
  with zero counts. That silence is itself a strong failure signal.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from traceguard.collect.otlp import SPAN_KIND_CLIENT, SPAN_KIND_SERVER, Span

NS = 1_000_000_000
_CALLEE_RE = re.compile(r"hipstershop\.(\w+?)Service/")
_IGNORED = ("grpc.health.v1.Health", "TraceService/Export")


def callee_of(span_name: str) -> str | None:
    """'hipstershop.CartService/GetCart' -> 'cartservice'; None if not an app RPC."""
    m = _CALLEE_RE.search(span_name)
    return f"{m.group(1).lower()}service" if m else None


def is_ignored(span_name: str) -> bool:
    return any(x in span_name for x in _IGNORED)


@dataclass
class _Bucket:
    durations: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    errors: dict[str, int] = field(default_factory=lambda: defaultdict(int))


def summarize(durations: list[float], errors: int) -> dict:
    """Request count, error rate and latency percentiles (ms) for one group of spans."""
    n = len(durations)
    if n == 0:
        return {"count": 0, "errors": 0, "error_rate": 0.0,
                "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "mean_ms": 0.0, "max_ms": 0.0}
    arr = np.asarray(durations, dtype=np.float64)
    p50, p95, p99 = np.percentile(arr, [50, 95, 99])
    return {"count": n, "errors": errors, "error_rate": errors / n,
            "p50_ms": float(p50), "p95_ms": float(p95), "p99_ms": float(p99),
            "mean_ms": float(arr.mean()), "max_ms": float(arr.max())}


class WindowAggregator:
    """Buckets spans by end time; `pop_ready` emits finished windows in order."""

    def __init__(self, window_s: int = 10, lateness_s: int = 20):
        self.window_ns = window_s * NS
        self.lateness_ns = lateness_s * NS
        self._svc: dict[int, _Bucket] = {}
        self._edge: dict[int, _Bucket] = {}
        self._next_window: int | None = None  # start (ns) of the next window to emit
        self.known_services: set[str] = set()
        self.known_edges: set[str] = set()
        self.dropped_late = 0
        self.max_end_ns: int | None = None  # latest span end time seen (event time)

    def clock(self, now_ns: int, caught_up: bool) -> int:
        """Reference time for closing windows.

        While a consumer is still catching up on a backlog, windows must close on *span* time,
        or they would be emitted before their spans arrive. Once caught up (Kafka has nothing
        more for us), wall-clock time is used, so a real outage with no spans at all still
        produces (empty) windows."""
        if caught_up or self.max_end_ns is None:
            return now_ns
        return min(now_ns, self.max_end_ns)

    def add(self, spans: list[Span]) -> None:
        for s in spans:
            if self.max_end_ns is None or s.end_ns > self.max_end_ns:
                self.max_end_ns = s.end_ns
            if is_ignored(s.name):
                continue
            if s.kind == SPAN_KIND_SERVER:
                key, store, known = s.service, self._svc, self.known_services
            elif s.kind == SPAN_KIND_CLIENT:
                callee = callee_of(s.name)
                if callee is None or callee == s.service:
                    continue
                key, store, known = f"{s.service}->{callee}", self._edge, self.known_edges
            else:
                continue
            w = (s.end_ns // self.window_ns) * self.window_ns
            if self._next_window is None:
                # start one lateness-period back so spans that arrive out of order at startup fit
                first = s.end_ns - self.lateness_ns
                self._next_window = (first // self.window_ns) * self.window_ns
            if w < self._next_window:
                self.dropped_late += 1
                continue
            b = store.setdefault(w, _Bucket())
            b.durations[key].append(s.duration_ms)
            if s.is_error:
                b.errors[key] += 1
            known.add(key)

    def pop_ready(self, now_ns: int) -> list[dict]:
        """Emit every window that ended more than `lateness` before `now_ns`, oldest first."""
        out: list[dict] = []
        if self._next_window is None:
            return out
        while self._next_window + self.window_ns + self.lateness_ns <= now_ns:
            w = self._next_window
            sb, eb = self._svc.pop(w, _Bucket()), self._edge.pop(w, _Bucket())
            out.append({
                "window_start": w // NS,
                "services": {k: summarize(sb.durations.get(k, []), sb.errors.get(k, 0))
                             for k in sorted(self.known_services)},
                "edges": {k: summarize(eb.durations.get(k, []), eb.errors.get(k, 0))
                          for k in sorted(self.known_edges)},
            })
            self._next_window = w + self.window_ns
        return out
