"""Structured JSON logs for services: one JSON object per line (ts, level, logger, msg, extras).

Each line also carries `request_id` (and `trace_id` when the caller sent a W3C traceparent) of
the HTTP request being handled. They live in context variables, which follow the request through
async code and threads started by the framework, so log calls do not need to pass them along.
"""

from __future__ import annotations

import json
import logging
import time
from contextvars import ContextVar

_STD = set(vars(logging.makeLogRecord({})))

REQUEST_ID: ContextVar[str | None] = ContextVar("traceguard_request_id", default=None)
TRACE_ID: ContextVar[str | None] = ContextVar("traceguard_trace_id", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + "Z",
               "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        for key, var in (("request_id", REQUEST_ID), ("trace_id", TRACE_ID)):
            value = var.get()
            if value is not None:
                out[key] = value
        out.update({k: v for k, v in vars(record).items() if k not in _STD and k != "message"})
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def setup(level: str = "INFO") -> None:
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level)
