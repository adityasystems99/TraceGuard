"""Agent Kafka consumer and durable work queue, with fake Kafka objects (no broker needed):
malformed -> DLQ + commit, valid -> DB row before commit, duplicates idempotent, DB failure ->
no commit + seek back, worker retries with leases."""

from __future__ import annotations

import json

import pytest
from confluent_kafka import KafkaError
from test_db import db_url, pg_url, store  # noqa: F401  (fixtures)

from traceguard.agent import worker
from traceguard.agent.worker import AlertConsumer, MalformedAlert, parse_alert

TOPIC = "traceguard.alerts"
GOOD = {"type": "incident_opened", "incident_id": "inc-k1", "window_start": 1_800_000_000,
        "schema_version": 1}


class Msg:
    def __init__(self, value, offset=7, key=b"inc-k1", error=None):
        self._value, self._offset, self._key, self._error = value, offset, key, error

    def value(self):
        return self._value

    def key(self):
        return self._key

    def topic(self):
        return TOPIC

    def partition(self):
        return 0

    def offset(self):
        return self._offset

    def error(self):
        return self._error


class FakeConsumer:
    def __init__(self, on_commit=None):
        self.commits, self.seeks, self.on_commit = [], [], on_commit

    def commit(self, message=None, asynchronous=True):
        assert asynchronous is False  # commits are synchronous, after the DB write
        if self.on_commit:
            self.on_commit(message)
        self.commits.append(message.offset())

    def seek(self, tp):
        self.seeks.append((tp.topic, tp.partition, tp.offset))


class FakeDLQ:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def send(self, msg, reason, error=None):
        self.sent.append((msg.offset(), reason))
        return self.ok


def j(d) -> bytes:
    return json.dumps(d).encode()


@pytest.mark.parametrize("value,reason", [
    (None, "empty_value"),
    (b"", "empty_value"),
    (b"{not json", "not_json"),
    (b"\xff\xfe", "not_json"),
    (b"[1, 2]", "not_an_object"),
    (j({"type": "incident_opened"}), "invalid_alert"),
    (j({"type": "something_else", "incident_id": "x"}), "invalid_alert"),
    (j({"type": "incident_opened", "incident_id": "bad id with spaces"}), "invalid_alert"),
    (j({"type": "incident_opened", "incident_id": "x", "window_start": "soon"}),
     "invalid_alert"),
    (j({**GOOD, "schema_version": 2}), "unsupported_schema_version"),
])
def test_malformed_message_goes_to_dlq_and_is_committed(store, value, reason):  # noqa: F811
    consumer, dlq = FakeConsumer(), FakeDLQ()
    out = AlertConsumer(store, consumer, dlq).handle(Msg(value))
    assert out == "malformed"
    assert dlq.sent == [(7, reason)] and consumer.commits == [7]
    assert store.events() == []


def test_parse_accepts_messages_without_schema_version():
    ev = parse_alert(j({"type": "incident_closed", "incident_id": "inc-1", "extra": [1]}))
    assert ev["extra"] == [1]
    with pytest.raises(MalformedAlert):
        parse_alert(j({**GOOD, "schema_version": "x"}))


def test_valid_message_is_stored_before_its_offset_is_committed(store):  # noqa: F811
    seen_at_commit = []
    consumer = FakeConsumer(on_commit=lambda m: seen_at_commit.append(len(store.events())))
    out = AlertConsumer(store, consumer, FakeDLQ()).handle(Msg(j(GOOD)))
    assert out == "stored" and consumer.commits == [7]
    assert seen_at_commit == [1]  # the row existed when the commit happened
    ev = store.events()[0]
    assert ev["payload"] == GOOD and ev["status"] == "queued" and ev["source"] == f"{TOPIC}/0/7"


def test_duplicate_delivery_is_idempotent(store):  # noqa: F811
    consumer = FakeConsumer()
    handler = AlertConsumer(store, consumer, FakeDLQ())
    assert handler.handle(Msg(j(GOOD), offset=7)) == "stored"
    assert handler.handle(Msg(j(GOOD), offset=9)) == "duplicate"  # redelivery / replay
    assert consumer.commits == [7, 9] and len(store.events()) == 1


def test_db_failure_is_not_committed_and_the_message_is_read_again(store, monkeypatch):  # noqa: F811
    def down(*a, **k):
        raise ConnectionError("database down")

    monkeypatch.setattr(store, "enqueue_event", down)
    consumer = FakeConsumer()
    assert AlertConsumer(store, consumer, FakeDLQ()).handle(Msg(j(GOOD), offset=11)) == \
        "db_error"
    assert consumer.commits == [] and consumer.seeks == [(TOPIC, 0, 11)]


def test_dlq_failure_still_moves_on(store):  # noqa: F811
    consumer = FakeConsumer()
    assert AlertConsumer(store, consumer, FakeDLQ(ok=False)).handle(Msg(b"oops")) == "malformed"
    assert consumer.commits == [7]


def test_kafka_errors_are_reported_not_committed(store):  # noqa: F811
    consumer = FakeConsumer()
    handler = AlertConsumer(store, consumer, FakeDLQ())
    assert handler.handle(None) == "idle"
    assert handler.handle(Msg(None, error=KafkaError(KafkaError._ALL_BROKERS_DOWN))) == \
        "kafka_error"
    assert handler.kafka_ok is False and consumer.commits == []


# ------------------------------------------------------------------ worker
def test_worker_runs_events_and_retries_failures(store, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TG_AGENT_MAX_ATTEMPTS", "3")
    store.enqueue_event(GOOD)
    store.enqueue_event({"type": "incident_closed", "incident_id": "inc-k1"})
    calls = []

    def handle(ev):
        calls.append(ev["type"])
        if ev["type"] == "incident_opened" and calls.count("incident_opened") < 3:
            raise RuntimeError("planner crashed")
        return "investigated" if ev["type"] == "incident_opened" else "closed"

    inflight: dict = {}
    first = worker.process_one(store, handle, "me", inflight)
    assert first["result"] == "error" and first["status"] == "queued"
    assert worker.process_one(store, handle, "me", inflight)["status"] == "queued"
    assert worker.process_one(store, handle, "me", inflight)["result"] == "investigated"
    # the close only ran after the open succeeded (per-incident order)
    assert worker.process_one(store, handle, "me", inflight)["result"] == "closed"
    assert worker.process_one(store, handle, "me", inflight) is None
    assert calls == ["incident_opened"] * 3 + ["incident_closed"] and inflight == {}
    assert {e["status"] for e in store.events()} == {"done"}


def test_worker_gives_up_after_max_attempts(store, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TG_AGENT_MAX_ATTEMPTS", "2")
    store.enqueue_event(GOOD)

    def handle(ev):
        raise RuntimeError("always")

    assert worker.process_one(store, handle, "me")["status"] == "queued"
    assert worker.process_one(store, handle, "me")["status"] == "failed"
    assert worker.process_one(store, handle, "me") is None
    assert "always" in store.events()[0]["last_error"]


def test_stale_alert_is_recorded_as_skipped(store):  # noqa: F811
    store.enqueue_event(GOOD)
    assert worker.process_one(store, lambda ev: "ignored_stale", "me")["status"] == "skipped"
    assert store.events()[0]["result"] == "ignored_stale"


def test_legacy_group_variable_is_honoured(monkeypatch):
    monkeypatch.delenv("TG_KAFKA_GROUP_AGENT", raising=False)
    monkeypatch.setenv("TG_AGENT_GROUP", "old-group")
    assert worker.agent_group() == "old-group"
    monkeypatch.setenv("TG_KAFKA_GROUP_AGENT", "new-group")
    assert worker.agent_group() == "new-group"
