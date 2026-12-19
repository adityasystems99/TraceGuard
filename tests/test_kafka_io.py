from dataclasses import dataclass

import pytest

from traceguard import kafka_io
from traceguard.settings import ConfigError

_VARS = ("TG_ENV", "TG_KAFKA_BOOTSTRAP", "TG_KAFKA", "TG_KAFKA_HOST",
         "TG_KAFKA_SECURITY_PROTOCOL", "TG_KAFKA_SASL_MECHANISM", "TG_KAFKA_SASL_USERNAME",
         "TG_KAFKA_SASL_PASSWORD", "TG_KAFKA_SASL_USERNAME_FILE", "TG_KAFKA_SASL_PASSWORD_FILE",
         "TG_KAFKA_SSL_CA_LOCATION", "TG_KAFKA_SSL_CERT_LOCATION", "TG_KAFKA_SSL_KEY_LOCATION",
         "TG_KAFKA_ALLOW_PLAINTEXT", "TG_TOPIC_SPANS", "TG_TOPIC_RISK", "TG_TOPIC_ALERTS",
         "TG_TOPIC_DLQ", "TG_KAFKA_GROUP_PREDICTOR", "TG_KAFKA_GROUP_AGENT")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)


def sample(counter, **labels):
    for metric in counter.collect():
        for s in metric.samples:
            if s.name.endswith("_total") and s.labels == labels:
                return s.value
    return 0.0


# ---------- bootstrap, topics, groups ----------

def test_bootstrap_defaults_and_legacy_aliases(monkeypatch):
    assert kafka_io.bootstrap_servers("serve") == "kafka:9092"
    assert kafka_io.bootstrap_servers("predictor") == "kafka:9092"
    assert kafka_io.bootstrap_servers("agent") == "localhost:29092"
    assert kafka_io.bootstrap_servers("agent", default="x:1") == "x:1"
    monkeypatch.setenv("TG_KAFKA", "legacy-serve:9092")
    monkeypatch.setenv("TG_KAFKA_HOST", "legacy-agent:29092")
    assert kafka_io.bootstrap_servers("serve") == "legacy-serve:9092"
    assert kafka_io.bootstrap_servers("agent") == "legacy-agent:29092"
    monkeypatch.setenv("TG_KAFKA_BOOTSTRAP", "b1:9093,b2:9093")
    assert kafka_io.bootstrap_servers("serve") == "b1:9093,b2:9093"
    assert kafka_io.bootstrap_servers("agent") == "b1:9093,b2:9093"


def test_topics_and_groups(monkeypatch):
    t = kafka_io.topics()
    assert (t.spans, t.risk, t.alerts, t.dlq) == ("otlp_spans", "traceguard.risk",
                                                  "traceguard.alerts", "traceguard.dlq")
    g = kafka_io.groups()
    assert (g.predictor, g.agent) == ("traceguard-predictor", "traceguard-agent")
    monkeypatch.setenv("TG_TOPIC_RISK", "prod.risk")
    monkeypatch.setenv("TG_KAFKA_GROUP_AGENT", "agent-prod")
    assert kafka_io.topics().risk == "prod.risk" and kafka_io.groups().agent == "agent-prod"


def test_schema_version_helpers():
    assert kafka_io.with_schema_version({"a": 1}) == {"a": 1, "schema_version": 1}
    assert kafka_io.is_supported_schema({"a": 1})  # missing means version 1
    assert kafka_io.is_supported_schema({"schema_version": 1})
    assert not kafka_io.is_supported_schema({"schema_version": 2})
    assert not kafka_io.is_supported_schema({"schema_version": "x"})
    assert kafka_io.risk_key(1700000000) == b"1700000000"
    assert kafka_io.alert_key("inc-1") == b"inc-1"


# ---------- client configs ----------

def test_plaintext_dev_config(monkeypatch):
    monkeypatch.setattr(kafka_io.socket, "gethostname", lambda: "pod-a")
    cfg = kafka_io.client_config("agent")
    assert cfg == {"bootstrap.servers": "localhost:29092", "client.id": "traceguard-agent-pod-a",
                   "security.protocol": "PLAINTEXT"}


def test_producer_and_consumer_configs():
    p = kafka_io.producer_config("predictor")
    assert p["enable.idempotence"] is True and p["acks"] == "all"
    assert p["compression.type"] == "lz4" and p["linger.ms"] == 20
    assert p["message.timeout.ms"] == 30000
    c = kafka_io.consumer_config("agent", "traceguard-agent")
    assert c["group.id"] == "traceguard-agent" and c["enable.auto.commit"] is False
    assert c["auto.offset.reset"] == "latest" and c["isolation.level"] == "read_committed"
    assert c["session.timeout.ms"] == 30000 and c["max.poll.interval.ms"] == 300000
    assert kafka_io.consumer_config("x", "g", offset_reset="earliest")["auto.offset.reset"] == \
        "earliest"


def test_sasl_ssl_config(monkeypatch):
    monkeypatch.setenv("TG_ENV", "prod")
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", "sasl_ssl")
    monkeypatch.setenv("TG_KAFKA_SASL_MECHANISM", "SCRAM-SHA-512")
    monkeypatch.setenv("TG_KAFKA_SASL_USERNAME", "tg")
    monkeypatch.setenv("TG_KAFKA_SASL_PASSWORD", "pw")
    monkeypatch.setenv("TG_KAFKA_SSL_CA_LOCATION", "/etc/kafka/ca.pem")
    cfg = kafka_io.producer_config("predictor")
    assert cfg["security.protocol"] == "SASL_SSL"
    assert cfg["sasl.mechanism"] == "SCRAM-SHA-512"
    assert (cfg["sasl.username"], cfg["sasl.password"]) == ("tg", "pw")
    assert cfg["ssl.ca.location"] == "/etc/kafka/ca.pem"
    assert "ssl.certificate.location" not in cfg


def test_sasl_credentials_from_files(monkeypatch, tmp_path):
    (tmp_path / "user").write_text("file-user\n", encoding="utf-8")
    (tmp_path / "pass").write_text("file-pass\n", encoding="utf-8")
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", "SASL_SSL")
    monkeypatch.setenv("TG_KAFKA_SASL_MECHANISM", "PLAIN")
    monkeypatch.setenv("TG_KAFKA_SASL_USERNAME", "env-user")
    monkeypatch.setenv("TG_KAFKA_SASL_USERNAME_FILE", str(tmp_path / "user"))
    monkeypatch.setenv("TG_KAFKA_SASL_PASSWORD_FILE", str(tmp_path / "pass"))
    cfg = kafka_io.client_config("agent")
    assert (cfg["sasl.username"], cfg["sasl.password"]) == ("file-user", "file-pass")


def test_mutual_tls_config(monkeypatch):
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", "SSL")
    monkeypatch.setenv("TG_KAFKA_SSL_CERT_LOCATION", "/certs/client.pem")
    with pytest.raises(ConfigError, match="TG_KAFKA_SSL_KEY_LOCATION"):
        kafka_io.client_config("agent")
    monkeypatch.setenv("TG_KAFKA_SSL_KEY_LOCATION", "/certs/client.key")
    cfg = kafka_io.client_config("agent")
    assert cfg["ssl.certificate.location"] == "/certs/client.pem"
    assert cfg["ssl.key.location"] == "/certs/client.key"
    assert "sasl.mechanism" not in cfg


def test_sasl_requires_mechanism_and_credentials(monkeypatch):
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", "SASL_SSL")
    with pytest.raises(ConfigError, match="TG_KAFKA_SASL_MECHANISM"):
        kafka_io.client_config("agent")
    monkeypatch.setenv("TG_KAFKA_SASL_MECHANISM", "SCRAM-SHA-256")
    monkeypatch.setenv("TG_KAFKA_SASL_USERNAME", "tg")
    with pytest.raises(ConfigError, match="TG_KAFKA_SASL_PASSWORD") as exc:
        kafka_io.client_config("agent")
    assert "tg" not in str(exc.value).replace("TG_", "")  # no credential value in the message


def test_unknown_protocol_rejected(monkeypatch):
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", "TLS")
    with pytest.raises(ConfigError, match="TG_KAFKA_SECURITY_PROTOCOL"):
        kafka_io.client_config("agent")


@pytest.mark.parametrize("protocol", ["PLAINTEXT", "SASL_PLAINTEXT"])
def test_plaintext_rejected_in_prod(monkeypatch, protocol):
    monkeypatch.setenv("TG_ENV", "staging")
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", protocol)
    monkeypatch.setenv("TG_KAFKA_SASL_MECHANISM", "PLAIN")
    monkeypatch.setenv("TG_KAFKA_SASL_USERNAME", "u")
    monkeypatch.setenv("TG_KAFKA_SASL_PASSWORD", "p")
    with pytest.raises(ConfigError, match="TG_KAFKA_ALLOW_PLAINTEXT"):
        kafka_io.producer_config("predictor")
    monkeypatch.setenv("TG_KAFKA_ALLOW_PLAINTEXT", "1")
    assert kafka_io.producer_config("predictor")["security.protocol"] == protocol


# ---------- dead-letter queue ----------

@dataclass
class FakeMessage:
    _value: bytes | None = b"\x00garbage"
    _key: bytes | None = b"k1"
    _topic: str = "otlp_spans"
    _partition: int = 2
    _offset: int = 41

    def value(self):
        return self._value

    def key(self):
        return self._key

    def topic(self):
        return self._topic

    def partition(self):
        return self._partition

    def offset(self):
        return self._offset


class FakeProducer:
    def __init__(self, fail=False):
        self.fail, self.produced, self.polls = fail, [], 0

    def produce(self, topic, value=None, key=None, headers=None, on_delivery=None):
        if self.fail:
            raise BufferError("local queue full")
        self.produced.append({"topic": topic, "value": value, "key": key,
                              "headers": dict(headers), "on_delivery": on_delivery})

    def poll(self, timeout):
        self.polls += 1
        return 0


def test_dead_letter_sends_original_bytes_with_headers():
    producer = FakeProducer()
    before = sample(kafka_io.DLQ_MESSAGES, component="test-dlq", topic="otlp_spans",
                    reason="decode_error")
    ok = kafka_io.DeadLetter(producer, "test-dlq").send(FakeMessage(), "decode_error",
                                                        ValueError("x" * 900))
    assert ok and producer.polls == 1
    sent = producer.produced[0]
    assert sent["topic"] == "traceguard.dlq"
    assert sent["value"] == b"\x00garbage" and sent["key"] == b"k1"
    h = sent["headers"]
    assert h["tg-reason"] == b"decode_error" and len(h["tg-error"]) == 500
    assert h["tg-source-topic"] == b"otlp_spans" and h["tg-source-partition"] == b"2"
    assert h["tg-source-offset"] == b"41" and h["tg-component"] == b"test-dlq"
    assert h["tg-schema-version"] == b"1"
    after = sample(kafka_io.DLQ_MESSAGES, component="test-dlq", topic="otlp_spans",
                   reason="decode_error")
    assert after == before + 1


def test_dead_letter_custom_topic_and_tombstone():
    producer = FakeProducer()
    kafka_io.DeadLetter(producer, "test-dlq", topic="custom.dlq").send(
        FakeMessage(_value=None, _key=None), "tombstone")
    assert producer.produced[0]["topic"] == "custom.dlq"
    assert producer.produced[0]["value"] is None
    assert producer.produced[0]["headers"]["tg-error"] == b""


def test_dead_letter_never_raises(caplog):
    before = sample(kafka_io.DLQ_FAILURES, component="test-dlq-fail", topic="otlp_spans")
    with caplog.at_level("ERROR"):
        ok = kafka_io.DeadLetter(FakeProducer(fail=True), "test-dlq-fail").send(
            FakeMessage(), "decode_error", "bad")
    assert ok is False
    assert "could not write to dead-letter topic" in caplog.text
    assert sample(kafka_io.DLQ_FAILURES, component="test-dlq-fail",
                  topic="otlp_spans") == before + 1


def test_dead_letter_delivery_failure_is_counted():
    producer = FakeProducer()
    kafka_io.DeadLetter(producer, "test-dlq-cb").send(FakeMessage(), "decode_error")
    before = sample(kafka_io.DLQ_FAILURES, component="test-dlq-cb", topic="otlp_spans")
    producer.produced[0]["on_delivery"]("broker gone", None)
    assert sample(kafka_io.DLQ_FAILURES, component="test-dlq-cb",
                  topic="otlp_spans") == before + 1


# ---------- consumer lag ----------

@dataclass
class TP:
    topic: str
    partition: int
    offset: int = -1001


class FakeConsumer:
    def __init__(self, positions, highs, broken=()):
        self.positions, self.highs, self.broken = positions, highs, broken

    def assignment(self):
        return [TP(t, p) for (t, p) in self.positions]

    def position(self, tps):
        return [TP(tp.topic, tp.partition, self.positions[(tp.topic, tp.partition)])
                for tp in tps]

    def get_watermark_offsets(self, tp, timeout=None, cached=False):
        if (tp.topic, tp.partition) in self.broken:
            raise RuntimeError("timeout")
        return 0, self.highs[(tp.topic, tp.partition)]


def test_consumer_lag():
    consumer = FakeConsumer({("a", 0): 90, ("a", 1): -1001, ("a", 2): 5},
                            {("a", 0): 100, ("a", 1): 50, ("a", 2): 9}, broken={("a", 2)})
    assert kafka_io.consumer_lag(consumer) == {("a", 0): 10}
    assert kafka_io.update_lag_metrics(consumer, "test-lag") == {("a", 0): 10}
    value = kafka_io.CONSUMER_LAG.labels("test-lag", "a", "0")._value.get()
    assert value == 10


def test_consumer_lag_never_raises():
    class Broken:
        def assignment(self):
            raise RuntimeError("closed")
    assert kafka_io.consumer_lag(Broken()) == {}
