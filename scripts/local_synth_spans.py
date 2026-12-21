"""DEVELOPMENT ONLY: send SYNTHETIC OTLP spans to a collector to exercise the pipeline end to end.

Healthy-looking Online Boutique traffic (frontend calls the other services). It proves that
spans flow collector -> Kafka -> predictor -> risk topic -> API. It says nothing about model
quality: the traffic is made up. Usage:
  python scripts/local_synth_spans.py --endpoint http://127.0.0.1:14318 --seconds 300
"""
from __future__ import annotations

import argparse
import os
import random
import time

import httpx
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1 import trace_pb2

CALLEES = ["productcatalogservice", "currencyservice", "cartservice", "recommendationservice",
           "checkoutservice", "shippingservice", "paymentservice", "emailservice", "adservice"]
SERVER, CLIENT = trace_pb2.Span.SPAN_KIND_SERVER, trace_pb2.Span.SPAN_KIND_CLIENT


def span(trace_id, parent, kind, name, start_ns, dur_ms):
    s = trace_pb2.Span(trace_id=trace_id, span_id=os.urandom(8), parent_span_id=parent or b"",
                       name=name, kind=kind, start_time_unix_nano=start_ns,
                       end_time_unix_nano=start_ns + int(dur_ms * 1e6))
    return s


def build(n_traces: int) -> ExportTraceServiceRequest:
    per_service: dict[str, list] = {}
    now = time.time_ns()
    for _ in range(n_traces):
        tid, t0 = os.urandom(16), now - random.randint(0, 500_000_000)
        root = span(tid, None, SERVER, "GET /", t0, random.uniform(40, 90))
        per_service.setdefault("frontend", []).append(root)
        for callee in random.sample(CALLEES, k=random.randint(2, 4)):
            dur = random.uniform(3, 25)
            client = span(tid, root.span_id, CLIENT, f"call {callee}", t0 + 2_000_000, dur + 1)
            server = span(tid, client.span_id, SERVER, f"/{callee}/Do", t0 + 3_000_000, dur)
            per_service["frontend"].append(client)
            per_service.setdefault(callee, []).append(server)
    req = ExportTraceServiceRequest()
    for svc, spans in per_service.items():
        rs = req.resource_spans.add()
        a = rs.resource.attributes.add()
        a.key, a.value.string_value = "service.name", svc
        rs.scope_spans.add().spans.extend(spans)
    return req


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="http://127.0.0.1:14318")
    ap.add_argument("--seconds", type=int, default=300)
    ap.add_argument("--traces-per-second", type=int, default=5)
    a = ap.parse_args()
    sent, end = 0, time.monotonic() + a.seconds
    with httpx.Client(timeout=5) as c:
        while time.monotonic() < end:
            body = build(a.traces_per_second).SerializeToString()
            r = c.post(a.endpoint + "/v1/traces", content=body,
                       headers={"Content-Type": "application/x-protobuf"})
            r.raise_for_status()
            sent += a.traces_per_second
            time.sleep(1)
    print(f"sent {sent} synthetic traces")
