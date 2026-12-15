"""Decode OTLP protobuf messages (as written by the collector's Kafka exporter) into flat spans."""

from __future__ import annotations

from dataclasses import dataclass

from opentelemetry.proto.trace.v1 import trace_pb2

SPAN_KIND_SERVER = 2
SPAN_KIND_CLIENT = 3
STATUS_ERROR = 2


@dataclass(frozen=True, slots=True)
class Span:
    service: str
    name: str
    kind: int
    span_id: bytes
    parent_span_id: bytes
    trace_id: bytes
    start_ns: int
    end_ns: int
    is_error: bool

    @property
    def duration_ms(self) -> float:
        return max(self.end_ns - self.start_ns, 0) / 1e6


def _attr_value(v) -> object:
    which = v.WhichOneof("value")
    return getattr(v, which) if which else None


def _is_error(span) -> bool:
    """A span is an error if its status is ERROR, or it carries an HTTP 5xx / non-OK gRPC code."""
    if span.status.code == STATUS_ERROR:
        return True
    for a in span.attributes:
        if a.key in ("http.status_code", "http.response.status_code"):
            val = _attr_value(a.value)
            try:
                if int(val) >= 500:
                    return True
            except (TypeError, ValueError):
                pass
        elif a.key == "rpc.grpc.status_code":
            val = _attr_value(a.value)
            try:
                if int(val) != 0:
                    return True
            except (TypeError, ValueError):
                pass
    return False


def decode_traces(payload: bytes) -> list[Span]:
    """Parse one Kafka message (OTLP TracesData protobuf) into a list of Span objects."""
    data = trace_pb2.TracesData()
    data.ParseFromString(payload)
    out: list[Span] = []
    for rs in data.resource_spans:
        service = "unknown"
        for a in rs.resource.attributes:
            if a.key == "service.name":
                service = str(_attr_value(a.value))
                break
        for ss in rs.scope_spans:
            for s in ss.spans:
                out.append(
                    Span(
                        service=service,
                        name=s.name,
                        kind=s.kind,
                        span_id=s.span_id,
                        parent_span_id=s.parent_span_id,
                        trace_id=s.trace_id,
                        start_ns=s.start_time_unix_nano,
                        end_ns=s.end_time_unix_nano,
                        is_error=_is_error(s),
                    )
                )
    return out
