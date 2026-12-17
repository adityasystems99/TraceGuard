"""Publish risk scores and alert events to Kafka.

Topics:
  traceguard.risk    one message per scored window (key = "risk")
  traceguard.alerts  one message per incident event, key = incident id, so consumers can
                     de-duplicate by (incident_id, type) even if a message is delivered twice.

Publishing is best-effort for the API: a Kafka outage must never stop predictions. The producer
retries by itself (idempotent producer, bounded timeout) and a circuit breaker skips publishing
while Kafka is down, counting what was dropped.
"""

from __future__ import annotations

import json
import logging

from traceguard.resilience import CircuitBreaker, CircuitOpenError

RISK_TOPIC = "traceguard.risk"
ALERT_TOPIC = "traceguard.alerts"
log = logging.getLogger("traceguard.publish")


def risk_message(pred: dict) -> dict:
    """The traceguard.risk payload (a compact view of one prediction)."""
    top = pred["suspects"][0] if pred.get("suspects") else {}
    return {"timestamp": pred["window_start"], "service": "frontend",
            "breach_probability": pred["failure_probability"], "risk_ratio": pred["risk_ratio"],
            "horizon_minutes": pred["horizon_s"] / 60, "mode": pred["mode"],
            "model_version": pred["model_version"], "incident_id": pred["incident_id"],
            "top_contributing_services": pred.get("suspects", []),
            "top_signals": pred.get("top_signals", []), "suspect": top.get("service")}


class Publisher:
    def __init__(self, bootstrap: str, producer=None):
        if producer is None:
            from confluent_kafka import Producer

            producer = Producer({"bootstrap.servers": bootstrap, "enable.idempotence": True,
                                 "message.timeout.ms": 10000, "retry.backoff.ms": 200,
                                 "socket.timeout.ms": 5000})
        self.producer = producer
        self.breaker = CircuitBreaker("kafka-publish", max_failures=3, reset_s=30)
        self.sent = 0
        self.dropped = 0

    def _send(self, topic: str, key: str, value: dict) -> None:
        def produce():
            self.producer.produce(topic, key=key.encode(), value=json.dumps(value).encode())
            self.producer.poll(0)

        try:
            self.breaker.call(produce)
            self.sent += 1
        except CircuitOpenError:
            self.dropped += 1
        except Exception as e:  # BufferError / KafkaException: count, log, keep serving
            self.dropped += 1
            log.warning("publish to %s failed: %r", topic, e)

    def publish(self, pred: dict, events: list[dict]) -> None:
        self._send(RISK_TOPIC, "risk", risk_message(pred))
        for ev in events:
            self._send(ALERT_TOPIC, ev["incident_id"], ev)

    def flush(self, timeout: float = 5.0) -> None:
        self.producer.flush(timeout)
