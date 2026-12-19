"""Publish risk scores and alert events to Kafka.

Topics (names from env, see traceguard.kafka_io.topics()):
  traceguard.risk    one message per scored window, key = str(window_start), so a window
                     published twice (e.g. during a failover) is recognisably the same window;
                     the value carries the compact risk fields plus the full prediction.
  traceguard.alerts  one message per incident event, key = incident id, so consumers can
                     de-duplicate by (incident_id, type) even if a message is delivered twice.
Every value carries "schema_version" (kafka_io.SCHEMA_VERSION).

Publishing is best-effort for the API: a Kafka outage must never stop predictions. The producer
is idempotent (no duplicates from its own retries), a circuit breaker skips publishing while the
local queue is full, and a delivery callback counts what Kafka actually acknowledged
(traceguard_published_total{topic,result}).
"""

from __future__ import annotations

import json
import logging

from traceguard import kafka_io
from traceguard.resilience import CircuitBreaker, CircuitOpenError
from traceguard.serve.metrics import PUBLISHED_TOTAL

RISK_TOPIC = "traceguard.risk"  # defaults; the live names come from TG_TOPIC_RISK/TG_TOPIC_ALERTS
ALERT_TOPIC = "traceguard.alerts"
log = logging.getLogger("traceguard.publish")


def _json_default(o):
    """numpy scalars/arrays (np.float32, np.bool_, ...) are not JSON types by themselves."""
    if hasattr(o, "item") and getattr(o, "shape", None) == ():
        return o.item()
    if hasattr(o, "tolist"):
        return o.tolist()
    raise TypeError(f"{type(o).__name__} is not JSON serializable")


def encode(value: dict) -> bytes:
    return json.dumps(value, default=_json_default).encode()


def risk_message(pred: dict) -> dict:
    """The traceguard.risk payload: a compact view of one prediction plus the full prediction
    (the API role serves GET /predict and /history from it)."""
    top = pred["suspects"][0] if pred.get("suspects") else {}
    return kafka_io.with_schema_version({
        "timestamp": pred["window_start"], "service": "frontend",
        "breach_probability": pred["failure_probability"], "risk_ratio": pred["risk_ratio"],
        "horizon_minutes": pred["horizon_s"] / 60, "mode": pred["mode"],
        "model_version": pred["model_version"], "incident_id": pred["incident_id"],
        "top_contributing_services": pred.get("suspects", []),
        "top_signals": pred.get("top_signals", []), "suspect": top.get("service"),
        "prediction": pred})


def prediction_from_risk(value: dict) -> dict:
    """Turn a traceguard.risk value back into a prediction dict (inverse of risk_message).

    Messages from older producers have no "prediction" field: the compact fields are mapped
    and the result is marked partial=True."""
    pred = value.get("prediction")
    if isinstance(pred, dict) and "window_start" in pred:
        return pred
    ratio = value.get("risk_ratio")
    return {"window_start": int(value["timestamp"]), "mode": value.get("mode"),
            "model_version": value.get("model_version"),
            "failure_probability": value.get("breach_probability"), "risk_ratio": ratio,
            "alert": bool(ratio is not None and ratio >= 1.0),
            "incident_id": value.get("incident_id"),
            "suspects": value.get("top_contributing_services", []),
            "top_signals": value.get("top_signals", []),
            "horizon_s": (value.get("horizon_minutes") or 0) * 60, "partial": True}


class Publisher:
    def __init__(self, bootstrap: str | None = None, producer=None, component: str = "serve",
                 risk_topic: str | None = None, alert_topic: str | None = None):
        if producer is None:
            from confluent_kafka import Producer

            producer = Producer(kafka_io.producer_config(component, bootstrap))
        t = kafka_io.topics()
        self.producer = producer
        self.risk_topic = risk_topic or t.risk
        self.alert_topic = alert_topic or t.alerts
        self.breaker = CircuitBreaker("kafka-publish", max_failures=3, reset_s=30)
        self.sent = 0  # handed to the producer (queued)
        self.dropped = 0  # refused locally (queue full / breaker open)
        self.delivered = 0  # acknowledged by Kafka
        self.failed = 0  # Kafka reported a delivery failure (e.g. timeout while it was down)

    def _on_delivery(self, topic: str):
        def callback(err, _msg) -> None:  # runs inside producer.poll()/flush()
            if err is None:
                self.delivered += 1
                PUBLISHED_TOTAL.labels(topic, "ok").inc()
            else:
                self.failed += 1
                PUBLISHED_TOTAL.labels(topic, "error").inc()
                log.error("message delivery to Kafka failed",
                          extra={"topic": topic, "error": str(err)[:300]})
        return callback

    def _send(self, topic: str, key: bytes, value: dict) -> None:
        def produce():
            self.producer.produce(topic, key=key, value=encode(value),
                                  on_delivery=self._on_delivery(topic))
            self.producer.poll(0)

        try:
            self.breaker.call(produce)
            self.sent += 1
        except CircuitOpenError:
            self.dropped += 1
            PUBLISHED_TOTAL.labels(topic, "dropped").inc()
        except Exception as e:  # BufferError / KafkaException: count, log, keep serving
            self.dropped += 1
            PUBLISHED_TOTAL.labels(topic, "dropped").inc()
            log.warning("publish to %s failed: %r", topic, e)

    def publish(self, pred: dict, events: list[dict]) -> None:
        self._send(self.risk_topic, kafka_io.risk_key(pred["window_start"]), risk_message(pred))
        for ev in events:
            self._send(self.alert_topic, kafka_io.alert_key(ev["incident_id"]),
                       kafka_io.with_schema_version(ev))

    def poll(self) -> None:
        """Serve delivery callbacks (call regularly from the consumer loop)."""
        try:
            self.producer.poll(0)
        except Exception as e:
            log.debug("producer poll failed: %r", e)

    def flush(self, timeout: float = 10.0) -> int:
        """Wait up to `timeout` s for queued messages; returns how many are still queued."""
        try:
            left = self.producer.flush(timeout)
        except Exception as e:
            log.error("producer flush failed: %r", e)
            return -1
        if left:
            log.error("messages still queued after flush", extra={"queued": left})
        return left or 0
