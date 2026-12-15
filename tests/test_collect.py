from opentelemetry.proto.trace.v1 import trace_pb2

from traceguard.collect.consumer import windows_to_rows
from traceguard.collect.otlp import SPAN_KIND_CLIENT, SPAN_KIND_SERVER, Span, decode_traces
from traceguard.collect.windows import NS, WindowAggregator, callee_of, summarize


def make_payload() -> bytes:
    data = trace_pb2.TracesData()
    rs = data.resource_spans.add()
    attr = rs.resource.attributes.add()
    attr.key = "service.name"
    attr.value.string_value = "frontend"
    ss = rs.scope_spans.add()
    ok = ss.spans.add(name="GET", kind=SPAN_KIND_SERVER, start_time_unix_nano=0,
                      end_time_unix_nano=5_000_000, span_id=b"a" * 8)
    ok.status.code = 0
    bad = ss.spans.add(name="hipstershop.CartService/GetCart", kind=SPAN_KIND_CLIENT,
                       start_time_unix_nano=0, end_time_unix_nano=1_000_000, span_id=b"b" * 8)
    a = bad.attributes.add()
    a.key = "rpc.grpc.status_code"
    a.value.int_value = 14
    return data.SerializeToString()


def span(service, kind, name, end_s, dur_ms=10.0, err=False):
    end = int(end_s * NS)
    return Span(service, name, kind, b"x", b"", b"t", end - int(dur_ms * 1e6), end, err)


def test_decode_traces_reads_service_kind_and_errors():
    spans = decode_traces(make_payload())
    assert [s.service for s in spans] == ["frontend", "frontend"]
    assert spans[0].kind == SPAN_KIND_SERVER and not spans[0].is_error
    assert spans[0].duration_ms == 5.0
    assert spans[1].is_error  # non-zero gRPC status code


def test_callee_parsing():
    assert callee_of("hipstershop.CartService/GetCart") == "cartservice"
    assert callee_of("/hipstershop.ProductCatalogService/ListProducts") == "productcatalogservice"
    assert callee_of("GET") is None


def test_summarize_empty_and_values():
    assert summarize([], 0)["count"] == 0
    s = summarize([10.0, 20.0, 30.0, 40.0], 1)
    assert s["count"] == 4 and s["error_rate"] == 0.25 and s["max_ms"] == 40.0


def test_aggregator_windows_edges_and_gaps():
    agg = WindowAggregator(window_s=10, lateness_s=5)
    agg.add([
        span("frontend", SPAN_KIND_SERVER, "GET", 1001, 20),
        span("frontend", SPAN_KIND_SERVER, "GET", 1002, 40, err=True),
        span("frontend", SPAN_KIND_CLIENT, "hipstershop.CartService/GetCart", 1003, 7),
        span("frontend", SPAN_KIND_SERVER, "/grpc.health.v1.Health/Check", 1004),  # ignored
        span("frontend", SPAN_KIND_SERVER, "GET", 1031, 10),  # window 1030, after a silent gap
    ])
    lead_in = agg.pop_ready(int(1014 * NS))  # only the empty lead-in window is finished
    assert [w["window_start"] for w in lead_in] == [990]
    out = agg.pop_ready(int(1046 * NS))
    assert [w["window_start"] for w in out] == [1000, 1010, 1020, 1030]
    first = out[0]
    assert first["services"]["frontend"]["count"] == 2
    assert first["services"]["frontend"]["error_rate"] == 0.5
    assert first["edges"]["frontend->cartservice"]["count"] == 1
    assert out[1]["services"]["frontend"]["count"] == 0  # silent window still emitted
    rows = windows_to_rows(out)
    assert {r["kind"] for r in rows} == {"svc", "edge"}


def test_late_spans_are_dropped():
    agg = WindowAggregator(window_s=10, lateness_s=0)
    agg.add([span("frontend", SPAN_KIND_SERVER, "GET", 1005)])
    agg.pop_ready(int(1030 * NS))
    agg.add([span("frontend", SPAN_KIND_SERVER, "GET", 1001)])
    assert agg.dropped_late == 1


def test_clock_uses_span_time_while_catching_up():
    agg = WindowAggregator(window_s=10, lateness_s=5)
    agg.add([span("frontend", SPAN_KIND_SERVER, "GET", 1001)])
    now = int(5000 * NS)  # wall clock far ahead: we are replaying a backlog
    assert agg.clock(now, caught_up=False) == agg.max_end_ns
    assert agg.pop_ready(agg.clock(now, caught_up=False)) == []  # nothing closed early
    assert agg.clock(now, caught_up=True) == now
