import json
import logging

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from traceguard import logjson, obs


def make_app(service="test-obs") -> FastAPI:
    app = FastAPI()
    log = logging.getLogger("test.obs.endpoint")

    @app.get("/items/{item_id}")
    def item(item_id: str):
        log.info("inside handler")
        return {"item": item_id, "request_id": logjson.REQUEST_ID.get(),
                "trace_id": logjson.TRACE_ID.get()}

    @app.get("/boom")
    def boom():
        raise HTTPException(418, "teapot")

    @app.get("/crash")
    def crash():
        raise RuntimeError("bug")

    obs.install_http_observability(app, service)
    obs.install_http_observability(app, service)  # second call is a no-op
    return app


def count(service, method, route, status):
    for metric in obs.HTTP_REQUESTS.collect():
        for s in metric.samples:
            if s.name.endswith("_total") and s.labels == {"service": service, "method": method,
                                                          "route": route, "status": status}:
                return s.value
    return 0.0


def observed(service, method, route):
    for metric in obs.HTTP_DURATION.collect():
        for s in metric.samples:
            if s.name.endswith("_count") and s.labels == {"service": service, "method": method,
                                                          "route": route}:
                return s.value
    return 0.0


def test_request_id_generated_and_echoed():
    r = TestClient(make_app()).get("/items/1")
    rid = r.headers["x-request-id"]
    assert len(rid) == 32 and int(rid, 16) >= 0  # uuid4 hex
    assert r.json()["request_id"] == rid
    assert logjson.REQUEST_ID.get() is None  # reset after the request


def test_client_request_id_kept_when_safe():
    r = TestClient(make_app()).get("/items/1", headers={"X-Request-ID": "web.abc-123_X"})
    assert r.headers["x-request-id"] == "web.abc-123_X"
    assert r.json()["request_id"] == "web.abc-123_X"


@pytest.mark.parametrize("bad", ["has space", "x" * 65, "semi;colon", "quote\"", ""])
def test_unsafe_request_id_replaced(bad):
    r = TestClient(make_app()).get("/items/1", headers={"X-Request-ID": bad})
    assert r.headers["x-request-id"] != bad and len(r.headers["x-request-id"]) == 32


def test_trace_id_from_traceparent():
    tp = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    r = TestClient(make_app()).get("/items/1", headers={"traceparent": tp})
    assert r.json()["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert obs.trace_id_from("garbage") is None
    assert obs.trace_id_from("00-" + "0" * 32 + "-00f067aa0ba902b7-01") is None


def test_metrics_use_route_templates():
    client = TestClient(make_app("svc-routes"))
    client.get("/items/abc")
    client.get("/items/def?secret=1")
    client.get("/no/such/path")
    client.get("/boom")
    assert count("svc-routes", "GET", "/items/{item_id}", "200") == 2
    assert count("svc-routes", "GET", "unmatched", "404") == 1
    assert count("svc-routes", "GET", "/boom", "418") == 1
    assert observed("svc-routes", "GET", "/items/{item_id}") == 2
    labels = {s.labels.get("route") for m in obs.HTTP_REQUESTS.collect() for s in m.samples}
    assert "/items/abc" not in labels and "/no/such/path" not in labels


def test_unhandled_exception_counted_as_500():
    client = TestClient(make_app("svc-crash"), raise_server_exceptions=False)
    r = client.get("/crash")
    assert r.status_code == 500
    assert count("svc-crash", "GET", "/crash", "500") == 1


class JsonLines(logging.Handler):
    """Formats records at emit time, like the real StreamHandler, and keeps the lines."""

    def __init__(self):
        super().__init__()
        self.setFormatter(logjson.JsonFormatter())
        self.lines: list[dict] = []

    def emit(self, record):
        self.lines.append(json.loads(self.format(record)))


@pytest.fixture()
def json_lines():
    handler = JsonLines()
    loggers = [logging.getLogger("traceguard.access"), logging.getLogger("test.obs.endpoint")]
    for lg in loggers:
        lg.addHandler(handler)
        lg.setLevel(logging.INFO)
    yield handler.lines
    for lg in loggers:
        lg.removeHandler(handler)
        lg.setLevel(logging.NOTSET)


def test_access_log_line_has_no_query_or_headers(json_lines):
    TestClient(make_app("svc-log")).get("/items/9?token=abc",
                                        headers={"Authorization": "Bearer secret-token",
                                                 "X-Request-ID": "rid-1"})
    access = [line for line in json_lines if line["logger"] == "traceguard.access"]
    assert len(access) == 1
    line = access[0]
    assert (line["method"], line["route"], line["status"], line["service"]) == \
        ("GET", "/items/{item_id}", 200, "svc-log")
    assert line["request_id"] == "rid-1" and line["duration_ms"] >= 0
    text = json.dumps(json_lines)
    assert "token=abc" not in text and "secret-token" not in text and "/items/9" not in text


def test_json_logs_carry_request_id(json_lines):
    TestClient(make_app()).get("/items/1", headers={"X-Request-ID": "rid-handler"})
    handler_line = next(line for line in json_lines if line["logger"] == "test.obs.endpoint")
    assert handler_line["request_id"] == "rid-handler"
    assert handler_line["msg"] == "inside handler"


def test_health_probes_are_not_logged_at_info(json_lines):
    app = make_app("svc-quiet")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    TestClient(app).get("/healthz")
    assert not [line for line in json_lines if line.get("route") == "/healthz"]
    assert count("svc-quiet", "GET", "/healthz", "200") == 1


def test_formatter_without_request_context():
    rec = logging.makeLogRecord({"name": "x", "msg": "hello", "levelname": "INFO"})
    data = json.loads(logjson.JsonFormatter().format(rec))
    assert "request_id" not in data and data["msg"] == "hello"
