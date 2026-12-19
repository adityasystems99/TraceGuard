"""HTTP observability for our FastAPI services: request ids, request metrics, access log.

install_http_observability(app, service) adds one small ASGI middleware that, per request:
  - takes the caller's X-Request-ID if it looks safe, otherwise creates one, and echoes it back;
  - puts it (and the trace id from a W3C `traceparent` header) into every JSON log line;
  - counts traceguard_http_requests_total{service,method,route,status} and times
    traceguard_http_request_duration_seconds{service,method,route};
  - writes one JSON access log line (method, route, status, duration; never query strings,
    headers or bodies).
`route` is the matched route template such as /incidents/{incident_id}, never the raw path, so
the number of metric series stays small; requests that match no route use "unmatched".
"""

from __future__ import annotations

import logging
import re
import time
import uuid

from prometheus_client import Counter, Histogram

from traceguard.logjson import REQUEST_ID, TRACE_ID

log = logging.getLogger("traceguard.access")

REQUEST_ID_HEADER = "x-request-id"
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_QUIET_ROUTES = {"/healthz", "/readyz", "/metrics"}  # probed/scraped every few seconds

HTTP_REQUESTS = Counter("traceguard_http_requests_total", "HTTP requests handled",
                        ["service", "method", "route", "status"])
HTTP_DURATION = Histogram("traceguard_http_request_duration_seconds", "HTTP request duration",
                          ["service", "method", "route"],
                          buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10))


def request_id_from(value: str | None) -> str:
    """The caller's request id when it matches ^[A-Za-z0-9._-]{1,64}$, else a new uuid4 hex."""
    if value and _SAFE_ID.match(value):
        return value
    return uuid.uuid4().hex


def trace_id_from(traceparent: str | None) -> str | None:
    """The trace id inside a W3C traceparent header, or None."""
    match = _TRACEPARENT.match(traceparent.strip().lower()) if traceparent else None
    if match is None or match.group(1) == "0" * 32:
        return None
    return match.group(1)


def _route_template(scope: dict) -> str:
    route = scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    return template if isinstance(template, str) and template else "unmatched"


class HttpObservabilityMiddleware:
    """Pure ASGI middleware (it also works for streaming responses and keeps contextvars)."""

    def __init__(self, app, service: str):
        self.app, self.service = app, service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        request_id = request_id_from(headers.get(REQUEST_ID_HEADER))
        scope.setdefault("state", {})["request_id"] = request_id
        rid_token = REQUEST_ID.set(request_id)
        trace_token = TRACE_ID.set(trace_id_from(headers.get("traceparent")))
        method = scope.get("method", "GET").upper()
        method = method if method in _METHODS else "OTHER"
        status = 500
        start = time.perf_counter()

        async def send_with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                out = [(k, v) for k, v in message.get("headers", [])
                       if k.lower() != REQUEST_ID_HEADER.encode()]
                out.append((REQUEST_ID_HEADER.encode(), request_id.encode()))
                message = {**message, "headers": out}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            elapsed = time.perf_counter() - start
            route = _route_template(scope)
            HTTP_REQUESTS.labels(self.service, method, route, str(status)).inc()
            HTTP_DURATION.labels(self.service, method, route).observe(elapsed)
            level = logging.DEBUG if route in _QUIET_ROUTES and status < 400 else logging.INFO
            log.log(level, "request", extra={"service": self.service, "method": method,
                                             "route": route, "status": status,
                                             "duration_ms": round(elapsed * 1000, 2)})
            TRACE_ID.reset(trace_token)
            REQUEST_ID.reset(rid_token)


def install_http_observability(app, service: str) -> None:
    """Add the request-id/metrics/access-log middleware to a FastAPI/Starlette app (once)."""
    if getattr(app.state, "tg_http_observability", False):
        return
    app.add_middleware(HttpObservabilityMiddleware, service=service)
    app.state.tg_http_observability = True
