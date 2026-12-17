"""Small resilience helpers used by every outbound call we own (Kafka, Prometheus, Jaeger, kubectl).

retry():        call a function again on failure, waiting base * 2^attempt plus random jitter.
CircuitBreaker: after `max_failures` failures in a row, stop calling for `reset_s` seconds and
                fail fast instead, then let one trial call through ("half-open").
Both are deliberately tiny so they are easy to read and to test with a fake clock.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable


class CircuitOpenError(RuntimeError):
    """Raised instead of calling a dependency whose circuit is open."""


def retry[T](fn: Callable[[], T], attempts: int = 3, base_s: float = 0.2, max_s: float = 2.0,
          retry_on: tuple[type[BaseException], ...] = (Exception,),
          sleep: Callable[[float], None] = time.sleep) -> T:
    """Run fn(); on a listed exception wait (exponential backoff + jitter) and try again."""
    for attempt in range(attempts):
        try:
            return fn()
        except retry_on:
            if attempt == attempts - 1:
                raise
            delay = min(max_s, base_s * 2 ** attempt)
            sleep(delay * (0.5 + random.random() / 2))  # jitter: 50-100% of the delay
    raise AssertionError("unreachable")


class CircuitBreaker:
    def __init__(self, name: str, max_failures: int = 5, reset_s: float = 30.0,
                 clock: Callable[[], float] = time.monotonic):
        self.name, self.max_failures, self.reset_s, self.clock = name, max_failures, reset_s, clock
        self.failures = 0
        self.opened_at: float | None = None

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half-open" if self.clock() - self.opened_at >= self.reset_s else "open"

    def call[T](self, fn: Callable[[], T]) -> T:
        if self.state == "open":
            raise CircuitOpenError(f"{self.name}: circuit open, failing fast")
        try:
            result = fn()
        except Exception:
            self.failures += 1
            if self.failures >= self.max_failures or self.state == "half-open":
                self.opened_at = self.clock()
            raise
        self.failures = 0
        self.opened_at = None
        return result
