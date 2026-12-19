"""Kafka client settings, topic names, message schema version, dead-letter queue and lag helper.

Every service builds its confluent_kafka config here, so TLS/SASL, topic names and consumer
groups are configured in one place from env vars:

  TG_KAFKA_BOOTSTRAP           bootstrap servers (legacy aliases: TG_KAFKA for serve,
                               TG_KAFKA_HOST for the agent)
  TG_KAFKA_SECURITY_PROTOCOL   PLAINTEXT (default) | SSL | SASL_SSL | SASL_PLAINTEXT
  TG_KAFKA_SASL_MECHANISM      PLAIN | SCRAM-SHA-256 | SCRAM-SHA-512 (required with SASL_*)
  TG_KAFKA_SASL_USERNAME/_PASSWORD   (or *_FILE: a mounted secret file)
  TG_KAFKA_SSL_CA_LOCATION, TG_KAFKA_SSL_CERT_LOCATION, TG_KAFKA_SSL_KEY_LOCATION
  TG_KAFKA_ALLOW_PLAINTEXT     must be true to use an unencrypted protocol in staging/prod

A dead-letter queue (DLQ) is a topic that keeps messages a consumer could not process, with
headers saying why, so the consumer can move on without losing the evidence.
This module does not import confluent_kafka: callers pass in their producer/consumer objects.
"""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass
from typing import Any

from prometheus_client import Counter, Gauge

from traceguard.settings import ConfigError, env_bool, env_secret, env_str, is_production_like

log = logging.getLogger("traceguard.kafka")

SCHEMA_VERSION = 1
PROTOCOLS = ("PLAINTEXT", "SSL", "SASL_SSL", "SASL_PLAINTEXT")
SASL_MECHANISMS = ("PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512")
_PLAINTEXT = ("PLAINTEXT", "SASL_PLAINTEXT")
_SERVE_COMPONENTS = ("serve", "predictor", "api")  # the inference service and its roles
HOST_DEFAULT_BOOTSTRAP = "localhost:29092"  # compose's host listener, used by host tools
SERVE_DEFAULT_BOOTSTRAP = "kafka:9092"  # compose-internal listener, used by the API container

DLQ_MESSAGES = Counter("traceguard_dlq_messages_total", "Messages sent to the dead-letter topic",
                       ["component", "topic", "reason"])
DLQ_FAILURES = Counter("traceguard_dlq_failures_total",
                       "Messages that could not be written to the dead-letter topic",
                       ["component", "topic"])
CONSUMER_LAG = Gauge("traceguard_kafka_consumer_lag",
                     "High watermark minus consumer position, per partition",
                     ["component", "topic", "partition"])
KAFKA_MESSAGES = Counter("traceguard_kafka_messages_total", "Kafka messages consumed by outcome",
                         ["component", "topic", "result"])


# ---------- topics and groups ----------

@dataclass(frozen=True)
class Topics:
    spans: str
    risk: str
    alerts: str
    dlq: str


@dataclass(frozen=True)
class Groups:
    predictor: str
    agent: str


def topics() -> Topics:
    return Topics(spans=env_str("TG_TOPIC_SPANS", "otlp_spans"),
                  risk=env_str("TG_TOPIC_RISK", "traceguard.risk"),
                  alerts=env_str("TG_TOPIC_ALERTS", "traceguard.alerts"),
                  dlq=env_str("TG_TOPIC_DLQ", "traceguard.dlq"))


def groups() -> Groups:
    return Groups(predictor=env_str("TG_KAFKA_GROUP_PREDICTOR", "traceguard-predictor"),
                  agent=env_str("TG_KAFKA_GROUP_AGENT", "traceguard-agent"))


# ---------- message schema ----------

def with_schema_version(value: dict) -> dict:
    """A copy of a risk/alert payload carrying the current schema_version."""
    return {**value, "schema_version": SCHEMA_VERSION}


def schema_version_of(value: dict) -> int | None:
    """The payload's schema version; 1 when absent (older producers); None when unreadable."""
    raw = value.get("schema_version", 1)
    if isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def is_supported_schema(value: dict) -> bool:
    """True when this code understands the payload (same major version)."""
    return schema_version_of(value) == SCHEMA_VERSION


def risk_key(window_start: Any) -> bytes:
    """Deterministic key for a traceguard.risk message: the window start."""
    return str(window_start).encode()


def alert_key(incident_id: Any) -> bytes:
    """Deterministic key for a traceguard.alerts message: the incident id."""
    return str(incident_id).encode()


# ---------- client configuration ----------

def bootstrap_servers(component: str, default: str | None = None) -> str:
    """TG_KAFKA_BOOTSTRAP, else the component's legacy variable, else the component default."""
    value = env_str("TG_KAFKA_BOOTSTRAP")
    if value:
        return value
    serve = component in _SERVE_COMPONENTS or component.startswith("serve")
    legacy = env_str("TG_KAFKA") if serve else env_str("TG_KAFKA_HOST")
    if legacy:
        return legacy
    if default:
        return default
    return SERVE_DEFAULT_BOOTSTRAP if serve else HOST_DEFAULT_BOOTSTRAP


def security_protocol() -> str:
    value = (env_str("TG_KAFKA_SECURITY_PROTOCOL", "PLAINTEXT") or "PLAINTEXT").upper()
    if value not in PROTOCOLS:
        raise ConfigError(f"TG_KAFKA_SECURITY_PROTOCOL must be one of {', '.join(PROTOCOLS)}, "
                          f"got {value!r}")
    return value


def check_plaintext_allowed(protocol: str) -> None:
    """In staging/prod an unencrypted protocol needs TG_KAFKA_ALLOW_PLAINTEXT=true."""
    if protocol in _PLAINTEXT and is_production_like() and not env_bool("TG_KAFKA_ALLOW_PLAINTEXT"):
        raise ConfigError(f"TG_KAFKA_SECURITY_PROTOCOL={protocol} sends data unencrypted; use SSL "
                          "or SASL_SSL, or set TG_KAFKA_ALLOW_PLAINTEXT=true to accept the risk")


def security_config() -> dict:
    """librdkafka security settings (security.protocol, sasl.*, ssl.*) from env vars."""
    protocol = security_protocol()
    check_plaintext_allowed(protocol)
    cfg: dict[str, Any] = {"security.protocol": protocol}
    if protocol.startswith("SASL"):
        mechanism = (env_str("TG_KAFKA_SASL_MECHANISM") or "").upper()
        if mechanism not in SASL_MECHANISMS:
            allowed = ", ".join(SASL_MECHANISMS)
            raise ConfigError(f"TG_KAFKA_SASL_MECHANISM must be one of {allowed} "
                              f"when TG_KAFKA_SECURITY_PROTOCOL={protocol}")
        username = env_secret("TG_KAFKA_SASL_USERNAME")
        password = env_secret("TG_KAFKA_SASL_PASSWORD")
        if not username or not password:
            raise ConfigError("TG_KAFKA_SASL_USERNAME and TG_KAFKA_SASL_PASSWORD (or their _FILE "
                              f"variants) are required when TG_KAFKA_SECURITY_PROTOCOL={protocol}")
        cfg.update({"sasl.mechanism": mechanism, "sasl.username": username,
                    "sasl.password": password})
    if protocol in ("SSL", "SASL_SSL"):
        ca = env_str("TG_KAFKA_SSL_CA_LOCATION")
        cert = env_str("TG_KAFKA_SSL_CERT_LOCATION")
        key = env_str("TG_KAFKA_SSL_KEY_LOCATION")
        if bool(cert) != bool(key):
            raise ConfigError("TG_KAFKA_SSL_CERT_LOCATION and TG_KAFKA_SSL_KEY_LOCATION must be "
                              "set together (mutual TLS)")
        if ca:
            cfg["ssl.ca.location"] = ca
        if cert:
            cfg["ssl.certificate.location"] = cert
            cfg["ssl.key.location"] = key
    return cfg


def client_config(component: str, default_bootstrap: str | None = None) -> dict:
    """Base config for any client: bootstrap servers, security and a recognisable client.id."""
    return {"bootstrap.servers": bootstrap_servers(component, default_bootstrap),
            "client.id": f"traceguard-{component}-{socket.gethostname()}",
            **security_config()}


def producer_config(component: str, default_bootstrap: str | None = None) -> dict:
    """Idempotent producer: no duplicates on internal retries, waits for all in-sync replicas."""
    return {**client_config(component, default_bootstrap),
            "enable.idempotence": True,
            "acks": "all",
            "compression.type": "lz4",
            "linger.ms": 20,
            "message.timeout.ms": 30000}


def consumer_config(component: str, group_id: str, offset_reset: str = "latest",
                    default_bootstrap: str | None = None) -> dict:
    """Consumer with manual commits: commit only after the message's effect is stored."""
    return {**client_config(component, default_bootstrap),
            "group.id": group_id,
            "enable.auto.commit": False,
            "auto.offset.reset": offset_reset,
            "session.timeout.ms": 30000,
            "max.poll.interval.ms": 300000,
            "isolation.level": "read_committed"}


# ---------- dead-letter queue ----------

def _field(msg: Any, name: str) -> Any:
    attr = getattr(msg, name, None)
    return attr() if callable(attr) else attr


class DeadLetter:
    """Copy a message that could not be processed to the DLQ topic, with headers saying why.

    send() never raises: if the DLQ write itself fails it logs at ERROR and counts
    traceguard_dlq_failures_total, so a broken DLQ never stops the main consumer.
    """

    def __init__(self, producer: Any, component: str, topic: str | None = None):
        self.producer, self.component = producer, component
        self.topic = topic or topics().dlq

    def send(self, msg: Any, reason: str, error: BaseException | str | None = None) -> bool:
        source_topic = "unknown"
        try:
            source_topic = str(_field(msg, "topic") or "unknown")
            partition, offset = _field(msg, "partition"), _field(msg, "offset")
            error_text = "" if error is None else (str(error) or type(error).__name__)
            headers = [("tg-reason", reason), ("tg-error", error_text[:500]),
                       ("tg-source-topic", source_topic),
                       ("tg-source-partition", str(partition)),
                       ("tg-source-offset", str(offset)),
                       ("tg-component", self.component),
                       ("tg-schema-version", str(SCHEMA_VERSION))]
            self.producer.produce(self.topic, value=_field(msg, "value"), key=_field(msg, "key"),
                                  headers=[(k, v.encode()) for k, v in headers],
                                  on_delivery=self._delivered(source_topic))
            self.producer.poll(0)
        except Exception as e:  # never let the DLQ break the consumer
            self._failed(source_topic, e)
            return False
        DLQ_MESSAGES.labels(self.component, source_topic, reason).inc()
        log.warning("message sent to dead-letter topic",
                    extra={"component": self.component, "source_topic": source_topic,
                           "reason": reason, "dlq_topic": self.topic})
        return True

    def _failed(self, source_topic: str, error: Any) -> None:
        DLQ_FAILURES.labels(self.component, source_topic).inc()
        log.error("could not write to dead-letter topic",
                  extra={"component": self.component, "source_topic": source_topic,
                         "dlq_topic": self.topic, "error": str(error)[:500]})

    def _delivered(self, source_topic: str):
        def callback(err, _msg) -> None:  # called later by producer.poll()/flush()
            if err is not None:
                self._failed(source_topic, err)
        return callback


# ---------- consumer lag ----------

def consumer_lag(consumer: Any, timeout_s: float = 1.0) -> dict[tuple[str, int], int]:
    """Lag per assigned partition: high watermark minus the consumer's position.

    Partitions without a known position (nothing consumed yet) or whose watermarks cannot be
    read are left out. Never raises: it feeds gauges and must not break a consumer loop.
    """
    lag: dict[tuple[str, int], int] = {}
    try:
        positions = consumer.position(consumer.assignment())
    except Exception as e:
        log.debug("consumer lag unavailable: %s", e)
        return lag
    for tp in positions:
        if tp.offset is None or tp.offset < 0:
            continue
        try:
            _low, high = consumer.get_watermark_offsets(tp, timeout=timeout_s, cached=False)
        except Exception as e:
            log.debug("watermarks unavailable for %s[%s]: %s", tp.topic, tp.partition, e)
            continue
        lag[(tp.topic, tp.partition)] = max(0, high - tp.offset)
    return lag


def update_lag_metrics(consumer: Any, component: str, timeout_s: float = 1.0) -> dict:
    """consumer_lag() written to traceguard_kafka_consumer_lag{component,topic,partition}."""
    lag = consumer_lag(consumer, timeout_s)
    for (topic, partition), value in lag.items():
        CONSUMER_LAG.labels(component, topic, str(partition)).set(value)
    return lag
