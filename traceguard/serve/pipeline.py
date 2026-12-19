"""Background Kafka work of the inference service.

SpanPipeline (roles all and predictor): spans -> 10 s windows -> predictions -> traceguard.risk /
traceguard.alerts.
  * One fixed consumer group (TG_KAFKA_GROUP_PREDICTOR). Kafka gives each partition to one
    member, so with several replicas one is active and the others are hot standbys.
  * When this replica is given the partition it rebuilds its window buffer from Kafka instead
    of waiting ~3 minutes: it seeks to the offset for now - (lookback + 3) windows. It also
    reads the tail of the risk/alert topics to learn the last window already published and
    whether an incident is open, and never re-publishes a window <= that one.
  * A bad message goes to the dead-letter topic; a window that fails is logged, counted and
    skipped; neither stops the consumer.
  * If the span stream goes silent for TG_PIPELINE_STALL_S while the consumer is caught up,
    windows stop (pipeline_stalled) instead of emitting empty windows that would look like a
    total traffic drop. The buffer restarts when spans return.

RiskReader (role api): follows traceguard.risk with assign() (no group, no commits), so any
number of API replicas can serve GET /predict and GET /history from it.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable

from traceguard import kafka_io
from traceguard.collect.otlp import decode_traces
from traceguard.collect.windows import WindowAggregator
from traceguard.serve import metrics as M
from traceguard.serve.config import ServeConfig
from traceguard.serve.history import (
    PredictionHistory,
    Recovered,
    decode_json,
    decode_values,
    read_tail,
    recover_state,
)
from traceguard.serve.predictor import Predictor
from traceguard.serve.publish import Publisher, prediction_from_risk

log = logging.getLogger("traceguard.serve")

POLL_S = 0.5
POP_EVERY_S = 1.0
CHECK_EVERY_S = 15.0  # broker round trip (list_topics) + lag gauges
LAST_ERROR_TTL_S = 120.0  # /health clears last_error after this long without a new error
FALLBACK_WARN_EVERY_S = 300.0
RECOVER_RISK_MESSAGES = 60  # per partition, read at takeover
RECOVER_ALERT_MESSAGES = 50
REPLAY_EXTRA_WINDOWS = 3
LOG_EVERY_S = 30.0  # rate limit for repeated warnings


def backoff_delay(attempt: int, base_s: float = 1.0, max_s: float = 30.0) -> float:
    """Exponential backoff with jitter (50-100 % of the delay)."""
    return min(max_s, base_s * 2 ** attempt) * (0.5 + random.random() / 2)


class ServeState:
    """What the HTTP endpoints read. Written by the background thread."""

    def __init__(self, cfg: ServeConfig, predictor: Predictor | None = None,
                 clock: Callable[[], float] = time.time):
        self.cfg, self.predictor, self.clock = cfg, predictor, clock
        self.history = PredictionHistory(cfg.history_windows)
        self.kafka_ok = False
        self.active = False
        self.pipeline_stalled = False
        self.last_window_at = 0.0
        self._error: str | None = None
        self._error_at = 0.0

    def set_error(self, message: str) -> None:
        self._error, self._error_at = message[:500], self.clock()

    @property
    def last_error(self) -> str | None:
        """The last background error, cleared after LAST_ERROR_TTL_S without a new one."""
        if self._error and self.clock() - self._error_at > LAST_ERROR_TTL_S:
            self._error = None
        return self._error

    def set_active(self, active: bool) -> None:
        self.active = active
        M.PREDICTOR_ACTIVE.set(1.0 if active else 0.0)

    def set_stalled(self, stalled: bool) -> None:
        self.pipeline_stalled = stalled
        M.PIPELINE_STALLED.set(1.0 if stalled else 0.0)


class _RateLimitedLog:
    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self._last: dict[str, float] = {}

    def __call__(self, key: str, level: int, msg: str, **extra) -> None:
        now = self.clock()
        if now - self._last.get(key, -1e18) >= LOG_EVERY_S:
            self._last[key] = now
            log.log(level, msg, extra=extra)


def record_metrics(state: ServeState, pred: dict) -> None:
    """Prediction gauges (names used by the Grafana dashboard)."""
    if pred["failure_probability"] is not None:
        M.PROB.set(pred["failure_probability"])
    M.RISK_RATIO.set(pred["risk_ratio"])
    M.INCIDENT_OPEN.set(1.0 if pred["incident_id"] else 0.0)
    M.FALLBACK.set(1.0 if pred["mode"] == "fallback" else 0.0)
    M.MODEL_INFO.clear()
    M.MODEL_INFO.labels(name=state.predictor.bundle["name"], version=pred["model_version"],
                        mode=pred["mode"]).set(1)
    M.ALERT.set(1.0 if pred["alert"] else 0.0)
    M.SLO_BREACH.set(1.0 if pred["slo_breach_now"] else 0.0)
    M.FE_P99.set(pred["frontend_p99_ms"])
    M.FE_ERR.set(pred["frontend_error_rate"])
    M.FE_RPS.set(pred["frontend_rps"])
    for s, v in pred["service_p95_ms"].items():
        M.SVC_P95.labels(service=s).set(v)
    for s, v in pred.get("service_caller_p95_ms", {}).items():
        M.CALLER_P95.labels(service=s).set(v)
    for s, v in pred["service_risk"].items():
        M.SVC_RISK.labels(service=s).set(v)
    ttf = pred.get("estimated_seconds_to_failure")
    M.TTF.set(ttf if ttf is not None else -1)
    M.SUSPECT.clear()
    m = pred["mitigation"]
    if pred["alert"]:
        M.SUSPECT.labels(service=m["service"], symptom=m["symptom"],
                         suggestion=m["suggestion"]).set(1)
    M.INFER.observe(pred["inference_seconds"])
    M.INPUT_DRIFT.set(pred.get("input_drift_ratio", 0.0))


# ---------------------------------------------------------------- Kafka client factories
def _error_cb(state: ServeState, component: str, rlog: _RateLimitedLog):
    def callback(err) -> None:  # librdkafka client-level errors (not tied to one message)
        from confluent_kafka import KafkaError

        M.KAFKA_ERRORS.labels(component, err.name()).inc()
        if err.code() == KafkaError._ALL_BROKERS_DOWN or err.fatal():
            state.kafka_ok = False
            state.set_error(f"kafka: {err.name()}")
        rlog(f"kafka-{err.name()}", logging.WARNING, "kafka client error",
             component=component, code=err.name(), error=err.str()[:300])
    return callback


def default_consumer_factory(cfg: ServeConfig, state: ServeState, rlog: _RateLimitedLog):
    def make():
        from confluent_kafka import Consumer

        conf = kafka_io.consumer_config(cfg.component, kafka_io.groups().predictor, "latest")
        conf["error_cb"] = _error_cb(state, cfg.component, rlog)
        return Consumer(conf)
    return make


def default_reader_factory(cfg: ServeConfig, state: ServeState, rlog: _RateLimitedLog):
    """A consumer used only with assign(): it never joins a group and never commits."""
    def make(purpose: str):
        from confluent_kafka import Consumer

        conf = {**kafka_io.client_config(cfg.component),
                "group.id": f"traceguard-{cfg.component}-{purpose}-reader",
                "enable.auto.commit": False, "enable.auto.offset.store": False,
                "isolation.level": "read_committed", "auto.offset.reset": "latest",
                "error_cb": _error_cb(state, cfg.component, rlog)}
        return Consumer(conf)
    return make


# ---------------------------------------------------------------- spans -> predictions
class SpanPipeline:
    def __init__(self, cfg: ServeConfig, state: ServeState, publisher: Publisher | None,
                 dlq: kafka_io.DeadLetter | None, consumer_factory: Callable[[], object],
                 reader_factory: Callable[[str], object] | None,
                 clock: Callable[[], float] = time.time):
        self.cfg, self.state, self.publisher, self.dlq = cfg, state, publisher, dlq
        self.consumer_factory, self.reader_factory, self.clock = (consumer_factory,
                                                                  reader_factory, clock)
        self.topic = kafka_io.topics().spans
        self.window_s = int(state.predictor.bundle["window_s"])
        self.agg = WindowAggregator(window_s=self.window_s)
        self.last_published: int | None = None
        self.caught_up = False
        self.last_msg_at = clock()
        self._last_pop = 0.0
        self._last_check = clock()
        self._last_fallback_warn = 0.0
        self._rlog = _RateLimitedLog(clock)

    # ----- ownership (rebalance callbacks run inside consumer.poll on this thread)
    def on_assign(self, consumer, partitions) -> None:
        if not partitions:
            return
        now = self.clock()
        self.agg = WindowAggregator(window_s=self.window_s)
        self.state.predictor.reset_buffer()
        self.state.set_stalled(False)
        rec = self.recover(now)
        self.last_published = rec.last_window
        self.state.predictor.policy.restore(rec.incident_id, rec.opened_at, rec.peak_ratio,
                                            rec.clear)
        replay_from = now - (self.state.predictor.lookback + REPLAY_EXTRA_WINDOWS) * self.window_s
        try:
            from confluent_kafka import TopicPartition

            wanted = [TopicPartition(p.topic, p.partition, int(replay_from * 1000))
                      for p in partitions]
            consumer.assign(consumer.offsets_for_times(wanted, timeout=10))
        except Exception as e:  # keep going from the committed/latest offsets
            log.warning("seek by timestamp failed; buffer will warm up from live data",
                        extra={"error": repr(e)[:300]})
            consumer.assign(partitions)
        self.last_msg_at = now
        self.state.set_active(True)
        self._check_partition_coverage(consumer, partitions)
        log.info("predictor active: this replica owns the span stream",
                 extra={"partitions": [p.partition for p in partitions],
                        "replay_from": int(replay_from), "last_published": rec.last_window,
                        "open_incident": rec.incident_id})

    def on_revoke(self, consumer, partitions) -> None:
        self._commit(consumer, asynchronous=False)
        self.state.set_active(False)
        log.info("predictor standby: span partitions revoked",
                 extra={"partitions": [p.partition for p in partitions]})

    def on_lost(self, consumer, partitions) -> None:
        self.state.set_active(False)
        log.warning("span partitions lost (session timed out); now standby")

    def _check_partition_coverage(self, consumer, partitions) -> None:
        try:
            meta = consumer.list_topics(self.topic, timeout=5).topics.get(self.topic)
            total = len(meta.partitions) if meta is not None else len(partitions)
        except Exception:
            return
        if len(partitions) < total:
            log.error("predictor owns only some span partitions: windows will be built from "
                      "part of the traffic; the spans topic must have one partition",
                      extra={"owned": len(partitions), "total": total})

    def recover(self, now: float) -> Recovered:
        """State published by the previous owner (or by this process before a restart)."""
        if self.publisher is None or self.reader_factory is None:
            return Recovered()
        try:
            reader = self.reader_factory("recover")
            try:
                t = kafka_io.topics()
                risk = read_tail(reader, t.risk, RECOVER_RISK_MESSAGES)
                alerts = read_tail(reader, t.alerts, RECOVER_ALERT_MESSAGES)
            finally:
                reader.close()
            return recover_state(decode_values(risk), decode_values(alerts),
                                 self.state.predictor.policy.off_ratio)
        except Exception as e:  # unknown history: never re-publish what may already be out
            log.error("could not read the risk/alert topics at takeover; replayed windows "
                      "will not be published", extra={"error": repr(e)[:300]})
            self.state.set_error(f"state recovery failed: {type(e).__name__}")
            return Recovered(last_window=int(now))

    # ----- messages and windows
    def handle(self, msg, now: float) -> None:
        err = msg.error()
        topic = msg.topic() or self.topic
        if err is not None:
            self._kafka_error(err, topic)
            return
        self.last_msg_at = now
        if self.state.pipeline_stalled:
            self._resume()
        try:
            spans = decode_traces(msg.value())
        except Exception as e:  # poison message: keep it in the DLQ and move on
            kafka_io.KAFKA_MESSAGES.labels(self.cfg.component, topic, "malformed").inc()
            if self.dlq is not None:
                self.dlq.send(msg, "decode_error", e)
            else:
                self._rlog("malformed", logging.WARNING, "malformed span message skipped",
                           topic=topic, offset=msg.offset(), error=repr(e)[:200])
            return
        kafka_io.KAFKA_MESSAGES.labels(self.cfg.component, topic, "ok").inc()
        M.SPANS.inc(len(spans))
        self.agg.add(spans)

    def _kafka_error(self, err, topic: str) -> None:
        from confluent_kafka import KafkaError, KafkaException

        if err.code() == KafkaError._PARTITION_EOF:
            return
        kafka_io.KAFKA_MESSAGES.labels(self.cfg.component, topic, "error").inc()
        self._rlog(f"msg-{err.name()}", logging.WARNING, "kafka error event", topic=topic,
                   code=err.name(), error=err.str()[:300])
        self.state.set_error(f"kafka: {err.name()}")
        if err.fatal():
            raise KafkaException(err)

    def _resume(self) -> None:
        log.info("span stream resumed after a stall; rebuilding the window buffer")
        self.agg = WindowAggregator(window_s=self.window_s)
        self.state.predictor.reset_buffer()
        self.state.set_stalled(False)

    def process_window(self, w: dict) -> dict | None:
        """Score one finished window and publish it. Never raises."""
        p, ws = self.state.predictor, int(w["window_start"])
        t0 = time.perf_counter()
        M.WINDOWS.inc()
        try:
            if self.last_published is not None and ws <= self.last_published:
                p.observe(w)  # already published by the previous owner: buffer only
                return None
            pred = p.push(w)
        except Exception as e:
            M.WINDOW_ERRORS.labels("predict").inc()
            log.error("window processing failed; window skipped",
                      extra={"window_start": ws, "error": repr(e)[:500]}, exc_info=True)
            self.state.set_error(f"window {ws}: {e!r}")
            return None
        self.state.last_window_at = self.clock()
        if pred is None:
            return None
        if pred["mode"] == "fallback" and p.model is not None:
            M.WINDOW_ERRORS.labels("inference").inc()
        events, p.events = p.events, []
        try:
            record_metrics(self.state, pred)
        except Exception as e:
            M.WINDOW_ERRORS.labels("metrics").inc()
            log.error("updating metrics failed", extra={"window_start": ws, "error": repr(e)})
        self.state.history.add(pred)
        for ev in events:
            log.info("alert event", extra={"event": ev["type"], "incident_id": ev["incident_id"],
                                           "mode": ev.get("mode"), "window_start": ws})
        if self.publisher is not None:
            self.publisher.publish(pred, events)
            M.PUBLISHED.labels(outcome="sent").set(self.publisher.sent)
            M.PUBLISHED.labels(outcome="dropped").set(self.publisher.dropped)
        self.last_published = ws
        M.PREDICTION_LATENCY.observe(time.perf_counter() - t0)
        return pred

    def tick(self, consumer, now: float) -> None:
        """Periodic work: close windows, stall detection, health checks."""
        if self.publisher is not None:
            self.publisher.poll()
        if now - self._last_pop >= POP_EVERY_S:
            self._last_pop = now
            if self.state.active:
                stalled = self.caught_up and now - self.last_msg_at >= self.cfg.pipeline_stall_s
                if stalled and not self.state.pipeline_stalled:
                    log.warning("span stream silent: no windows are emitted until data returns",
                                extra={"silent_s": round(now - self.last_msg_at, 1)})
                self.state.set_stalled(stalled)
                if not stalled:
                    windows = self.agg.pop_ready(self.agg.clock(int(now * 1e9), self.caught_up))
                    for w in windows:
                        self.process_window(w)
                    if windows:
                        self._commit(consumer, asynchronous=True)
        if now - self._last_check >= CHECK_EVERY_S:
            self._last_check = now
            self.check_connectivity(consumer)
            kafka_io.update_lag_metrics(consumer, self.cfg.component)
            self._warn_fallback(now)

    def _warn_fallback(self, now: float) -> None:
        p = self.state.predictor
        if p.mode == "fallback" and now - self._last_fallback_warn >= FALLBACK_WARN_EVERY_S:
            self._last_fallback_warn = now
            log.warning("FALLBACK MODE: the model is not loaded; predictions come from the "
                        "SLO-proximity rule", extra={"error": p.load_error})

    def check_connectivity(self, consumer) -> bool:
        """A real broker round trip (metadata request)."""
        try:
            consumer.list_topics(self.topic, timeout=5)
        except Exception as e:
            self.state.kafka_ok = False
            self.state.set_error(f"kafka unreachable: {type(e).__name__}")
            return False
        self.state.kafka_ok = True
        return True

    def is_caught_up(self, consumer) -> bool:
        """No messages waiting: our position is at the (cached) high watermark everywhere."""
        try:
            for tp in consumer.position(consumer.assignment()):
                _low, high = consumer.get_watermark_offsets(tp, cached=True)
                if high >= 0 and tp.offset >= 0 and tp.offset < high:
                    return False
        except Exception:
            return True
        return True

    def _commit(self, consumer, asynchronous: bool) -> None:
        try:
            consumer.commit(asynchronous=asynchronous)
        except Exception as e:  # nothing consumed yet (_NO_OFFSET) or broker down
            log.debug("commit skipped: %r", e)

    # ----- the loop
    def session(self, stop: threading.Event) -> None:
        consumer = self.consumer_factory()
        try:
            consumer.list_topics(self.topic, timeout=5)  # fail fast if the broker is unreachable
            self.state.kafka_ok = True
            consumer.subscribe([self.topic], on_assign=self.on_assign, on_revoke=self.on_revoke,
                               on_lost=self.on_lost)
            while not stop.is_set():
                msg = consumer.poll(POLL_S)
                now = self.clock()
                if msg is None:
                    self.caught_up = self.is_caught_up(consumer)
                else:
                    self.caught_up = False
                    self.handle(msg, now)
                self.tick(consumer, now)
        finally:
            if self.state.active:
                self._commit(consumer, asynchronous=False)
            self.state.set_active(False)
            try:
                consumer.close()  # leaves the group, so a standby takes over at once
            except Exception as e:
                log.warning("closing the consumer failed: %r", e)

    def run(self, stop: threading.Event) -> None:
        attempt = 0
        while not stop.is_set():
            try:
                self.session(stop)
                attempt = 0
            except Exception as e:
                self.state.kafka_ok = False
                self.state.set_error(f"consumer: {e!r}")
                delay = backoff_delay(attempt)
                attempt += 1
                log.error("span consumer failed; reconnecting",
                          extra={"error": repr(e)[:500], "retry_in_s": round(delay, 1)},
                          exc_info=True)
                stop.wait(delay)


# ---------------------------------------------------------------- api role: risk topic reader
class RiskReader:
    def __init__(self, cfg: ServeConfig, state: ServeState, reader_factory: Callable[[str], object],
                 clock: Callable[[], float] = time.time):
        self.cfg, self.state, self.reader_factory, self.clock = cfg, state, reader_factory, clock
        self.topic = kafka_io.topics().risk
        self._assigned: set[int] = set()
        self._rlog = _RateLimitedLog(clock)

    def handle(self, msg) -> None:
        err = msg.error()
        if err is not None:
            kafka_io.KAFKA_MESSAGES.labels(self.cfg.component, self.topic, "error").inc()
            self._rlog(f"err-{err.name()}", logging.WARNING, "kafka error event",
                       topic=self.topic, code=err.name())
            return
        try:
            pred = prediction_from_risk(decode_json(msg))
            int(pred["window_start"])
        except Exception as e:  # skip; the predictor owns the DLQ for its own output
            kafka_io.KAFKA_MESSAGES.labels(self.cfg.component, self.topic, "malformed").inc()
            self._rlog("malformed", logging.WARNING, "unreadable risk message skipped",
                       topic=self.topic, offset=msg.offset(), error=repr(e)[:200])
            return
        kafka_io.KAFKA_MESSAGES.labels(self.cfg.component, self.topic, "ok").inc()
        self.state.history.add(pred)
        self.state.last_window_at = self.clock()

    def assign(self, consumer) -> None:
        """Assign every partition, starting TG_HISTORY_WINDOWS messages before its end."""
        from confluent_kafka import TopicPartition

        meta = consumer.list_topics(self.topic, timeout=5).topics.get(self.topic)
        self.state.kafka_ok = True
        if meta is None or meta.error is not None or not meta.partitions:
            if not self._assigned:
                self._rlog("no-topic", logging.WARNING, "risk topic not found yet",
                           topic=self.topic)
            return
        parts = sorted(meta.partitions)
        if set(parts) == self._assigned:
            return
        starts = []
        for p in parts:
            low, high = consumer.get_watermark_offsets(TopicPartition(self.topic, p), timeout=5)
            starts.append(TopicPartition(self.topic, p,
                                         max(low, high - self.cfg.history_windows)))
        consumer.assign(starts)
        self._assigned = set(parts)
        log.info("api reading the risk topic", extra={"topic": self.topic, "partitions": parts})

    def session(self, stop: threading.Event) -> None:
        consumer = self.reader_factory("api")
        self._assigned = set()
        try:
            self.assign(consumer)
            last_check = self.clock()
            while not stop.is_set():
                msg = consumer.poll(POLL_S)
                if msg is not None:
                    self.handle(msg)
                now = self.clock()
                if now - last_check >= CHECK_EVERY_S:
                    last_check = now
                    try:
                        self.assign(consumer)  # broker round trip + picks up new partitions
                    except Exception as e:
                        self.state.kafka_ok = False
                        self.state.set_error(f"kafka unreachable: {type(e).__name__}")
        finally:
            try:
                consumer.close()
            except Exception as e:
                log.warning("closing the risk reader failed: %r", e)

    def run(self, stop: threading.Event) -> None:
        attempt = 0
        while not stop.is_set():
            try:
                self.session(stop)
                attempt = 0
            except Exception as e:
                self.state.kafka_ok = False
                self.state.set_error(f"risk reader: {e!r}")
                delay = backoff_delay(attempt)
                attempt += 1
                log.error("risk reader failed; reconnecting",
                          extra={"error": repr(e)[:500], "retry_in_s": round(delay, 1)})
                stop.wait(delay)
