"""Background work of the agent service: Kafka alert consumer, durable work queue, ticker.

Consumer (at-least-once): each message from TG_TOPIC_ALERTS is validated, written to the
alert_events table (idempotent on incident id + event type) and only THEN its offset is
committed. A crash before the commit means the message is read again, and the DB key turns the
repeat into a no-op. Messages that cannot be processed (not JSON, not an object, missing
fields, unknown schema version, empty value) go to the dead-letter topic with the reason, are
committed, and the consumer carries on. If the DB write fails the offset is not committed: the
consumer seeks back to the message and retries with backoff.

Worker: takes events from the DB with a lease (TG_AGENT_LEASE_S, default 600 s). If a replica
dies mid-investigation, the lease runs out and another replica runs the event again; failed
events are retried up to TG_AGENT_MAX_ATTEMPTS (default 3) times.

Ticker: approval expiry, stuck-execution recovery, task reminders/escalations. With several
replicas it runs only on the one holding a PostgreSQL advisory lock (SQLite: always).
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from traceguard import kafka_io
from traceguard.agent import approvals, workflows
from traceguard.agent.metrics import (
    APPROVAL_EXECUTIONS,
    CONSUMER_FAILURES,
    INCIDENT_SECONDS,
    INCIDENTS,
    WORK_QUEUE_DEPTH,
)
from traceguard.agent.store import Store
from traceguard.settings import env_float, env_int, env_str

log = logging.getLogger("traceguard.agent.worker")
COMPONENT = "agent"
HEALTH_CHECK_S = 30.0


def lease_s() -> float:
    return env_float("TG_AGENT_LEASE_S", 600.0)


def max_attempts() -> int:
    return env_int("TG_AGENT_MAX_ATTEMPTS", 3)


def agent_group() -> str:
    """TG_KAFKA_GROUP_AGENT; the legacy TG_AGENT_GROUP still works."""
    return env_str("TG_KAFKA_GROUP_AGENT") or env_str("TG_AGENT_GROUP") or kafka_io.groups().agent


# ---------------------------------------------------------------- alert validation
class AlertEvent(BaseModel):
    """What an alert message must contain; other fields pass through unchanged."""
    model_config = ConfigDict(extra="allow")
    type: Literal["incident_opened", "incident_closed"]
    incident_id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9._:-]+$")
    window_start: float | None = None


class MalformedAlert(ValueError):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}"[:500])
        self.reason, self.detail = reason, detail[:500]


def parse_alert(value: bytes | str | None) -> dict:
    """The alert as a dict, or MalformedAlert(reason) for the dead-letter topic."""
    if value is None or len(value) == 0:
        raise MalformedAlert("empty_value", "message has no value (tombstone)")
    try:
        data = json.loads(value)
    except (ValueError, UnicodeDecodeError) as e:
        raise MalformedAlert("not_json", type(e).__name__) from None
    if not isinstance(data, dict):
        raise MalformedAlert("not_an_object", type(data).__name__)
    if not kafka_io.is_supported_schema(data):
        raise MalformedAlert("unsupported_schema_version", str(data.get("schema_version"))[:50])
    try:
        AlertEvent.model_validate(data)
    except ValidationError as e:
        fields = ",".join(".".join(map(str, err["loc"])) for err in e.errors())
        raise MalformedAlert("invalid_alert", f"bad fields: {fields}") from None
    return data


# ---------------------------------------------------------------- consumer
class AlertConsumer:
    """Handles one polled message at a time; the Kafka consumer and DLQ are passed in."""

    def __init__(self, store: Store, consumer, dlq=None, wake: threading.Event | None = None):
        self.store, self.consumer, self.dlq, self.wake = store, consumer, dlq, wake
        self.kafka_ok = True

    def handle(self, msg) -> str:
        """Returns idle | kafka_error | malformed | stored | duplicate | db_error."""
        if msg is None:
            return "idle"
        err = msg.error()
        if err is not None:
            return self._kafka_error(err)
        topic = msg.topic()
        try:
            ev = parse_alert(msg.value())
        except MalformedAlert as e:
            kafka_io.KAFKA_MESSAGES.labels(COMPONENT, topic, "malformed").inc()
            if self.dlq is None or not self.dlq.send(msg, e.reason, e.detail):
                log.error("malformed alert could not be dead-lettered; skipping it",
                          extra={"reason": e.reason, "topic": topic,
                                 "partition": msg.partition(), "offset": msg.offset()})
            self._commit(msg)
            return "malformed"
        try:
            new = self.store.enqueue_event(
                ev, source=f"{topic}/{msg.partition()}/{msg.offset()}")
        except Exception as e:  # DB down: do not commit, read the message again later
            kafka_io.KAFKA_MESSAGES.labels(COMPONENT, topic, "error").inc()
            CONSUMER_FAILURES.labels("db_write").inc()
            log.error("could not store alert event; will retry",
                      extra={"incident_id": ev.get("incident_id"), "error": type(e).__name__})
            self._rewind(msg)
            return "db_error"
        kafka_io.KAFKA_MESSAGES.labels(COMPONENT, topic, "ok").inc()
        self._commit(msg)
        if new and self.wake is not None:
            self.wake.set()
        return "stored" if new else "duplicate"

    def _kafka_error(self, err) -> str:
        from confluent_kafka import KafkaError

        code = err.code()
        if code == KafkaError._PARTITION_EOF:
            return "idle"
        if code in (KafkaError._ALL_BROKERS_DOWN, KafkaError._TRANSPORT) or err.fatal():
            self.kafka_ok = False
        CONSUMER_FAILURES.labels("kafka").inc()
        log.warning("kafka consumer error", extra={"error": err.str(), "code": code})
        return "kafka_error"

    def _commit(self, msg) -> None:
        try:
            self.consumer.commit(message=msg, asynchronous=False)
        except Exception as e:  # the next commit covers it; a redelivery is a no-op
            CONSUMER_FAILURES.labels("commit").inc()
            log.warning("offset commit failed", extra={"error": str(e)[:300]})

    def _rewind(self, msg) -> None:
        from confluent_kafka import TopicPartition

        try:
            self.consumer.seek(TopicPartition(msg.topic(), msg.partition(), msg.offset()))
        except Exception as e:
            CONSUMER_FAILURES.labels("seek").inc()
            log.warning("seek back failed", extra={"error": str(e)[:300]})


def _backoff(attempt: int, cap: float = 30.0) -> float:
    return min(cap, 2 ** attempt) * (0.5 + random.random() / 2)


def run_consumer(store: Store, state, stop: threading.Event,
                 wake: threading.Event | None = None) -> None:
    """Consume alerts until `stop` is set. state.kafka_ok reflects a real broker round trip."""
    from confluent_kafka import Consumer, Producer

    topic = kafka_io.topics().alerts
    group = agent_group()
    offset_reset = env_str("TG_AGENT_OFFSET_RESET", "latest")
    dlq_producer = None
    failures = 0
    while not stop.is_set():
        consumer = None
        try:
            if dlq_producer is None:
                dlq_producer = Producer(kafka_io.producer_config(COMPONENT))
            consumer = Consumer(kafka_io.consumer_config(COMPONENT, group, offset_reset))
            consumer.subscribe([topic])
            consumer.list_topics(topic, timeout=5)  # raises if the broker is unreachable
            state.kafka_ok = True
            handler = AlertConsumer(store, consumer, kafka_io.DeadLetter(dlq_producer, COMPONENT),
                                    wake)
            log.info("alert consumer connected", extra={"topic": topic, "group": group})
            last_check, db_failures = time.monotonic(), 0
            while not stop.is_set():
                out = handler.handle(consumer.poll(0.5))
                if out == "db_error":
                    db_failures += 1
                    stop.wait(_backoff(db_failures))
                elif out in ("stored", "duplicate", "malformed"):
                    db_failures = 0
                if time.monotonic() - last_check >= HEALTH_CHECK_S or not handler.kafka_ok:
                    consumer.list_topics(topic, timeout=5)
                    handler.kafka_ok = state.kafka_ok = True
                    kafka_io.update_lag_metrics(consumer, COMPONENT)
                    last_check = time.monotonic()
                failures = 0
        except Exception as e:
            state.kafka_ok = False
            failures += 1
            CONSUMER_FAILURES.labels("connect").inc()
            log.warning("kafka consumer error, reconnecting",
                        extra={"error": str(e)[:300], "attempt": failures})
            stop.wait(_backoff(failures))
        finally:
            if consumer is not None:
                try:
                    consumer.close()  # leaves the group cleanly; offsets were committed
                except Exception:
                    pass
    state.kafka_ok = False
    if dlq_producer is not None:
        dlq_producer.flush(5)


# ---------------------------------------------------------------- work queue
def process_one(store: Store, handle, owner: str, inflight: dict | None = None) -> dict | None:
    """Lease the next event and run handle(event) -> result string. None when idle."""
    attempts_allowed = max_attempts()
    row = store.lease_event(owner, lease_s(), attempts_allowed)
    if row is None:
        return None
    if inflight is not None:
        inflight["event_id"] = row["id"]
    ev, t0 = row["payload"], time.monotonic()
    try:
        result = handle(ev)
    except Exception as e:
        status = store.fail_event(row["id"], owner, f"{type(e).__name__}: {e}", attempts_allowed)
        INCIDENTS.labels("error").inc()
        log.exception("alert event failed", extra={"incident_id": ev.get("incident_id"),
                                                   "event": ev.get("type"), "next": status})
        return {"event_id": row["id"], "result": "error", "status": status}
    finally:
        INCIDENT_SECONDS.observe(time.monotonic() - t0)
        if inflight is not None:
            inflight.pop("event_id", None)
    status = "skipped" if result.startswith("ignored") else "done"
    if not store.finish_event(row["id"], owner, status, result):
        log.warning("lease lost before the event finished", extra={"event_id": row["id"]})
    INCIDENTS.labels(result).inc()
    log.info("alert event handled", extra={"incident_id": ev.get("incident_id"),
                                           "event": ev.get("type"), "result": result})
    return {"event_id": row["id"], "result": result, "status": status}


def run_worker(store: Store, handle, owner: str, stop: threading.Event,
               wake: threading.Event, inflight: dict) -> None:
    poll_s = env_float("TG_AGENT_POLL_S", 1.0)
    while not stop.is_set():
        try:
            done = process_one(store, handle, owner, inflight)
            WORK_QUEUE_DEPTH.set(store.work_queue_depth())
        except Exception as e:  # DB unavailable: wait and try again
            log.warning("work queue unavailable", extra={"error": type(e).__name__})
            done = None
        if done is None:
            wake.wait(poll_s)
            wake.clear()


# ---------------------------------------------------------------- ticker
def tick(store: Store, now: float | None = None) -> list[dict]:
    """One round of periodic jobs. Returns what happened (for logs and tests)."""
    now = now or time.time()
    events: list[dict] = []
    for row in store.expire_approvals(approvals.approval_ttl_s(), now=now):
        store.audit(row["incident_id"], 0, "approval_expired",
                    {"approval_id": row["id"], "reason": "TTL passed or incident resolved"})
        events.append({"event": "approval_expired", "approval_id": row["id"]})
    for row in store.recover_stuck_executions(approvals.exec_timeout_s(), now=now):
        APPROVAL_EXECUTIONS.labels(row["action"], "unknown").inc()
        store.audit(row["incident_id"], 0, "approval_executed", store.approval(row["id"]))
        log.error("approval stuck in executing marked unknown; a person must verify",
                  extra={"approval_id": row["id"]})
        events.append({"event": "approval_unknown", "approval_id": row["id"]})
    events += workflows.check_tasks(store, now=now)
    return events


def run_ticker(store: Store, leader, stop: threading.Event) -> None:
    period = env_float("TG_TASK_CHECK_S", 30.0)
    while not stop.wait(period):
        try:
            if not leader.held():
                continue
            for e in tick(store):
                log.info("ticker event", extra=e)
        except Exception:
            log.exception("ticker round failed")
