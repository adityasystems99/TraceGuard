"""Read-only investigation tools for the incident agent.

Each tool has a Pydantic input model, a plain-language description (shown to the LLM), and
returns (result, evidence). Every evidence item gets an id such as "trace:4bf92f...",
"promql:q3", "log:cartservice:1a2b3c4d" or "deploy:frontend-6c95cbd7fc"; the Toolbox records
them, and the brief verifier only accepts claims that cite ids recorded in the same incident.

Backends are injectable: `LiveBackend` talks to the TraceGuard API, Prometheus, Jaeger and
kubectl (with timeouts, retries and circuit breakers); tests pass a backend that replays
recorded responses. No tool can change the cluster: `LiveBackend.kubectl` refuses any verb
other than get/describe/logs/events. Actions that change things go through
`LiveBackend.kubectl_write`, which only approvals.py calls after a human approval; it is never
retried, has its own circuit breaker and re-checks the allow-list itself.

kubectl: TG_KUBECTL (binary, default "kubectl"), TG_KUBE_CONTEXT (default "kind-traceguard" in
dev/test, empty in staging/prod = no --context flag, i.e. the pod's service-account
credentials), TG_NAMESPACE (default "default").
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from traceguard.collect.windows import is_ignored
from traceguard.data.dataset import SERVICES
from traceguard.resilience import CircuitBreaker, retry
from traceguard.settings import env_float, env_int, env_str, is_production_like

ROOT = Path(__file__).resolve().parents[2]
Service = Literal[tuple(SERVICES)]  # type: ignore[valid-type]


# ---------------------------------------------------------------- backends
READ_VERBS = ("get", "describe", "logs", "events")
MAX_LOG_CHARS = 2_000_000  # cap on kubectl logs text searched with a regex
MAX_LINE_CHARS = 2_000


def kube_context() -> str:
    """TG_KUBE_CONTEXT; default kind-traceguard in dev/test, none (in-cluster) in staging/prod."""
    default = "" if is_production_like() else "kind-traceguard"
    value = os.environ.get("TG_KUBE_CONTEXT")
    return default if value is None else value.strip()


class KubectlNotInstalled(RuntimeError):
    """The kubectl binary is not in this image (the backend image no longer ships it)."""


class LiveBackend:
    """Real HTTP + kubectl calls, each with a timeout, retries (backoff + jitter) and a breaker.

    Reads (get_json, kubectl) are retried; the mutating kubectl_write is not, and it has its
    own breaker so failing read tools cannot block an approved action (and vice versa)."""

    def __init__(self):
        env = os.environ.get
        self.api = env("TG_API_URL", "http://localhost:8000")
        self.prom = env("TG_PROM_URL", "http://localhost:9090")
        self.jaeger = env("TG_JAEGER_URL", "http://localhost:16686")
        self.kubectl_bin = env_str("TG_KUBECTL", "kubectl")
        self.context = kube_context()
        self.namespace = env("TG_NAMESPACE", "default").strip() or "default"
        self.write_timeout = env_float("TG_KUBECTL_WRITE_TIMEOUT_S", 20.0)
        self.breakers: dict[str, CircuitBreaker] = {}

    def _breaker(self, name: str) -> CircuitBreaker:
        return self.breakers.setdefault(name, CircuitBreaker(name, max_failures=3, reset_s=30))

    def get_json(self, base: str, path: str, params: dict | None = None,
                 timeout: float = 5.0) -> dict:
        import httpx

        url = {"api": self.api, "prom": self.prom, "jaeger": self.jaeger}[base] + path

        def call():
            r = httpx.get(url, params=params, timeout=timeout)
            r.raise_for_status()
            return r.json()

        return self._breaker(base).call(lambda: retry(call, attempts=3, base_s=0.3))

    def _cmd(self, namespace: str, args: list[str]) -> list[str]:
        ctx = ["--context", self.context] if self.context else []
        return [self.kubectl_bin, *ctx, "-n", namespace, *args]

    def _require_kubectl(self) -> None:
        """A clear error, outside the retry and breaker, when the binary is missing.

        The backend image ships without kubectl (its bundled Go binary carried unfixed HIGH
        vulnerabilities), so the Kubernetes tools and approved actions report this instead of a
        bare FileNotFoundError; the agent then states that this evidence is unavailable."""
        if shutil.which(self.kubectl_bin) is None:
            raise KubectlNotInstalled(
                f"kubectl ({self.kubectl_bin!r}) is not installed in this image: Kubernetes "
                "evidence (logs, deploys, config changes, deployment and pod state) and "
                "approved scale/rollback actions are unavailable")

    def kubectl(self, args: list[str], timeout: float = 15.0) -> str:
        """Read-only kubectl (get/describe/logs/events), retried with backoff."""
        if not args or args[0] not in READ_VERBS:
            raise PermissionError(f"kubectl verb {args[:1]} is not a read-only verb")
        self._require_kubectl()
        cmd = self._cmd(self.namespace, args)

        def call():
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            if p.returncode != 0:
                raise RuntimeError(p.stderr.strip()[:500])
            return p.stdout

        return self._breaker("kubectl").call(lambda: retry(call, attempts=2, base_s=0.5))

    def kubectl_write(self, args: list[str], namespace: str | None = None,
                      timeout: float | None = None) -> str:
        """One mutating kubectl call for an approved action: allow-listed, never retried.

        A timeout raises ExecutionTimeout (the effect is unknown and must be checked by a
        person); a non-zero exit raises RuntimeError."""
        from traceguard.agent.approvals import ExecutionTimeout, check_write_command

        namespace = namespace or self.namespace
        check_write_command(args, namespace)
        self._require_kubectl()
        cmd = self._cmd(namespace, args)
        limit = timeout or self.write_timeout

        def call():
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=limit)
            except subprocess.TimeoutExpired:
                raise ExecutionTimeout(
                    f"kubectl {args[0]} did not finish within {limit:.0f}s") from None
            if p.returncode != 0:
                raise RuntimeError(p.stderr.strip()[:500])
            return p.stdout

        return self._breaker("kubectl-write").call(call)

    def now(self) -> float:
        return time.time()


# ---------------------------------------------------------------- tool inputs
class In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetRisk(In):
    service: Service | None = Field(None, description="optional: one service's abnormality")


class GetRootCauseRanking(In):
    incident_id: str


class QueryTraces(In):
    service: Service
    minutes: int = Field(10, ge=1, le=60)
    kind: Literal["slow", "error", "any"] = "slow"


class QueryMetrics(In):
    promql: str = Field(min_length=1, max_length=400)
    minutes: int = Field(15, ge=1, le=180)


class SearchLogs(In):
    service: Service
    pattern: str = Field("error|exception|timeout|fail|refused|unavailable", max_length=200)
    minutes: int = Field(15, ge=1, le=120)


class Window(In):
    minutes: int = Field(60, ge=1, le=1440)


class K8sDescribe(In):
    kind: Literal["deployment", "pods"]
    service: Service


class SearchRunbooks(In):
    query: str = Field(min_length=1, max_length=200)


class GetServiceOwner(In):
    service: Service


# ---------------------------------------------------------------- tool implementations
def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:8]


def get_risk(b, ctx, a: GetRisk):
    p = b.get_json("api", "/predict")
    res = {"window_start": p["window_start"], "mode": p.get("mode"),
           "failure_probability": p.get("failure_probability"),
           "risk_ratio": p.get("risk_ratio"), "alert": p.get("alert"),
           "slo_breach_now": p.get("slo_breach_now"), "frontend_p99_ms": p.get("frontend_p99_ms"),
           "frontend_error_rate": p.get("frontend_error_rate"),
           "frontend_rps": p.get("frontend_rps"), "incident_id": p.get("incident_id")}
    if a.service:
        res["service_risk"] = p.get("service_risk", {}).get(a.service)
    eid = f"risk:{p['window_start']}"
    return res, [{"id": eid, "kind": "risk", "detail": json.dumps(res)}]


def get_root_cause_ranking(b, ctx, a: GetRootCauseRanking):
    alert = ctx.get("alert", {})
    res = {"rule": alert.get("ranking_rule", "z-score"), "at_alert": alert.get("suspects", []),
           "top_signals_at_alert": alert.get("top_signals", [])}
    ev = [{"id": f"rank:{a.incident_id}", "kind": "risk",
           "detail": f"ranking recorded when the alert opened: {json.dumps(res)}"}]
    try:
        p = b.get_json("api", "/predict")
        res["now"] = p.get("suspects", [])
        ev.append({"id": f"rank:now:{p['window_start']}", "kind": "risk",
                   "detail": f"ranking now: {json.dumps(res['now'])}"})
    except Exception as e:  # degrade: the alert-time ranking is still useful
        res["now_error"] = repr(e)
    return res, ev


def query_traces(b, ctx, a: QueryTraces):
    params = {"service": a.service, "lookback": f"{a.minutes}m", "limit": 20}
    if a.kind == "slow":
        params["minDuration"] = "300ms"
    elif a.kind == "error":
        params["tags"] = json.dumps({"error": "true"})
    data = b.get_json("jaeger", "/api/traces", params).get("data", [])
    # health checks and telemetry export are not user requests (same rule as the aggregator)
    data = [{**t, "spans": [s for s in t["spans"] if not is_ignored(s["operationName"])]}
            for t in data]
    data = [t for t in data if t["spans"]]
    def own(t):  # this service's spans in the trace (the root span is always the slowest)
        procs = t.get("processes", {})
        return [s for s in t["spans"]
                if procs.get(s.get("processID"), {}).get("serviceName") == a.service]

    data = [t for t in data if own(t)]
    out, ev = [], []
    for t in sorted(data, key=lambda t: -max(s["duration"] for s in own(t)))[:5]:
        spans = t["spans"]
        slow = max(own(t), key=lambda s: s["duration"])
        errors = sum(1 for s in spans for tag in s.get("tags", [])
                     if tag.get("key") == "error" and tag.get("value") in (True, "true"))
        item = {"trace_id": t["traceID"],
                "duration_ms": round(max(s["duration"] for s in spans) / 1000, 1),
                "spans": len(spans), "error_spans": errors,
                "slowest_span": {"service": a.service, "operation": slow["operationName"],
                                 "ms": round(slow["duration"] / 1000, 1)}}
        out.append(item)
        ev.append({"id": f"trace:{t['traceID']}", "kind": "trace", "detail": json.dumps(item)})
    return {"service": a.service, "kind": a.kind, "traces": out, "found": len(data)}, ev


def query_metrics(b, ctx, a: QueryMetrics):
    end = b.now()
    data = b.get_json("prom", "/api/v1/query_range",
                      {"query": a.promql, "start": end - 60 * a.minutes, "end": end,
                       "step": "30s"})
    series = []
    for s in data.get("data", {}).get("result", [])[:10]:
        vals = [float(v) for _, v in s.get("values", []) if v not in ("NaN", "+Inf", "-Inf")]
        series.append({"labels": s.get("metric", {}), "points": len(vals),
                       "last": vals[-1] if vals else None,
                       "max": max(vals) if vals else None, "min": min(vals) if vals else None})
    ctx["promql_n"] = ctx.get("promql_n", 0) + 1
    eid = f"promql:q{ctx['promql_n']}"
    res = {"promql": a.promql, "minutes": a.minutes, "series": series}
    return res, [{"id": eid, "kind": "metric", "detail": json.dumps(res)}]


# A quantified group that itself contains a quantifier, e.g. (a+)+ or (\w*)*: the classic
# shape of catastrophic backtracking. Python's re has no timeout, so such patterns are refused.
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)\s*(?:[+*]|\{\d)")


def safe_regex(pattern: str) -> re.Pattern:
    """Compile an LLM-supplied pattern with bounds: length <= 200, no nested quantifiers, no
    backreferences. Raises ValueError with a short reason otherwise."""
    if len(pattern) > 200:
        raise ValueError("pattern longer than 200 characters")
    if _NESTED_QUANTIFIER.search(pattern) or re.search(r"\\[1-9]|\(\?P=", pattern):
        raise ValueError("pattern has nested quantifiers or backreferences")
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise ValueError(f"invalid regex: {e}") from None


def search_logs(b, ctx, a: SearchLogs):
    rx = safe_regex(a.pattern)
    text = b.kubectl(["logs", f"deploy/{a.service}", f"--since={a.minutes}m", "--tail=2000"])
    text = text[-MAX_LOG_CHARS:]  # bounded input: at most 2000 lines, each cut to 2000 chars
    hits = [ln.strip() for ln in (x[:MAX_LINE_CHARS] for x in text.splitlines())
            if rx.search(ln)]
    shown = hits[-5:]
    ev = [{"id": f"log:{a.service}:{_sha(ln)}", "kind": "log", "detail": ln[:500]}
          for ln in shown]
    return {"service": a.service, "matches": len(hits),
            "lines": [{"id": e["id"], "line": e["detail"]} for e in ev]}, ev


def _within(ts: str, since: float) -> bool:
    return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")) >= since


def list_recent_deploys(b, ctx, a: Window):
    items = json.loads(b.kubectl(["get", "rs", "-o", "json"])).get("items", [])
    since = b.now() - 60 * a.minutes
    out, ev = [], []
    for rs in items:
        md = rs["metadata"]
        if not _within(md["creationTimestamp"], since):
            continue
        item = {"replicaset": md["name"], "created": md["creationTimestamp"],
                "revision": md.get("annotations", {}).get("deployment.kubernetes.io/revision"),
                "images": [c["image"] for c in rs["spec"]["template"]["spec"]["containers"]]}
        out.append(item)
        ev.append({"id": f"deploy:{md['name']}", "kind": "deploy", "detail": json.dumps(item)})
    return {"minutes": a.minutes, "deploys": out}, ev


def list_config_changes(b, ctx, a: Window):
    items = json.loads(b.kubectl(["get", "configmaps", "-o", "json"])).get("items", [])
    since = b.now() - 60 * a.minutes
    out, ev = [], []
    for cm in items:
        md = cm["metadata"]
        times = [f.get("time") for f in md.get("managedFields", []) if f.get("time")]
        last = max(times) if times else md["creationTimestamp"]
        if _within(last, since):
            item = {"configmap": md["name"], "changed": last}
            out.append(item)
            ev.append({"id": f"config:{md['name']}", "kind": "deploy", "detail": json.dumps(item)})
    return {"minutes": a.minutes, "changes": out}, ev


def k8s_describe(b, ctx, a: K8sDescribe):
    if a.kind == "deployment":
        d = json.loads(b.kubectl(["get", "deployment", a.service, "-o", "json"]))
        st, sp = d.get("status", {}), d["spec"]
        res = {"deployment": a.service, "replicas": sp.get("replicas"),
               "ready": st.get("readyReplicas", 0),
               "revision": d["metadata"].get("annotations", {})
               .get("deployment.kubernetes.io/revision"),
               "images": [c["image"] for c in sp["template"]["spec"]["containers"]],
               "conditions": [{"type": c["type"], "status": c["status"],
                               "reason": c.get("reason")} for c in st.get("conditions", [])]}
    else:
        pods = json.loads(b.kubectl(["get", "pods", "-l", f"app={a.service}", "-o", "json"]))
        res = {"service": a.service, "pods": []}
        for p in pods.get("items", []):
            cs = p.get("status", {}).get("containerStatuses", [])
            res["pods"].append({
                "name": p["metadata"]["name"], "phase": p["status"].get("phase"),
                "restarts": sum(c.get("restartCount", 0) for c in cs),
                "last_termination": [c.get("lastState", {}).get("terminated", {}).get("reason")
                                     for c in cs if c.get("lastState", {}).get("terminated")],
                "last_restart_at": max((c["lastState"]["terminated"].get("finishedAt") or ""
                                        for c in cs if c.get("lastState", {}).get("terminated")),
                                       default=None)})
    eid = f"k8s:{a.kind}/{a.service}"
    return res, [{"id": eid, "kind": "k8s", "detail": json.dumps(res)}]


def search_runbooks(b, ctx, a: SearchRunbooks):
    terms = [t for t in re.findall(r"[a-z0-9]+", a.query.lower()) if len(t) > 2]
    scored = []
    for f in sorted((ROOT / "docs" / "runbooks").glob("*.md")):
        text = f.read_text(encoding="utf-8")
        low = text.lower()
        score = sum(low.count(t) for t in terms)
        if score:
            title = text.splitlines()[0].lstrip("# ").strip()
            steps = text.split("## Steps", 1)[-1].strip()[:700] if "## Steps" in text else ""
            scored.append((score, f.stem, title, steps))
    scored.sort(key=lambda x: -x[0])
    out = [{"id": f"runbook:{stem}", "title": title, "steps": steps}
           for _, stem, title, steps in scored[:2]]
    return {"query": a.query, "runbooks": out}, [
        {"id": o["id"], "kind": "runbook", "detail": o["title"]} for o in out]


def get_service_owner(b, ctx, a: GetServiceOwner):
    owners = yaml.safe_load((ROOT / "deploy" / "ownership.yaml").read_text(encoding="utf-8"))
    o = owners["services"].get(a.service, owners["default"])
    res = {"service": a.service, **o}
    return res, [{"id": f"owner:{a.service}", "kind": "owner", "detail": json.dumps(res)}]


@dataclass
class Tool:
    name: str
    description: str
    model: type[In]
    fn: object


TOOLS = {t.name: t for t in [
    Tool("get_risk", "Latest TraceGuard prediction: failure probability, risk ratio "
         "(>= 1 means alerting), mode, frontend p99 and error rate; optionally one service's "
         "abnormality score.", GetRisk, get_risk),
    Tool("get_root_cause_ranking", "Ranked suspect services when the alert opened and now. "
         "Rule 'call-path': a caller whose callees all look slow from its side is blamed first, "
         "otherwise blame follows the call graph to the deepest elevated service; 'z-score': "
         "most abnormal downstream service. Scores are robust z of latency/error.",
         GetRootCauseRanking, get_root_cause_ranking),
    Tool("query_traces", "Sample recent traces through a service from Jaeger (slow, error or "
         "any): end-to-end duration and that service's slowest span in each.", QueryTraces,
         query_traces),
    Tool("query_metrics", "Run a PromQL range query on Prometheus. Useful series: "
         "traceguard_service_p95_ms{service=...} (inside the service), "
         "traceguard_service_caller_p95_ms{service=...} (as its callers see it, includes the "
         "network), traceguard_service_risk{service=...}, "
         "traceguard_frontend_p99_ms, traceguard_frontend_error_rate, traceguard_risk_ratio.",
         QueryMetrics, query_metrics),
    Tool("search_logs", "Search a service's recent container logs (kubectl logs) with a "
         "regex; returns the last matching lines.", SearchLogs, search_logs),
    Tool("list_recent_deploys", "ReplicaSets created in the last N minutes (deploys / "
         "rollouts).", Window, list_recent_deploys),
    Tool("list_config_changes", "ConfigMaps changed in the last N minutes.", Window,
         list_config_changes),
    Tool("k8s_describe", "Deployment status (replicas, readiness, revision, image) or the "
         "service's pods (phase, restarts, last termination reason).", K8sDescribe,
         k8s_describe),
    Tool("search_runbooks", "Keyword search over the team runbooks in docs/runbooks.",
         SearchRunbooks, search_runbooks),
    Tool("get_service_owner", "Owning team, on-call and channel for a service.",
         GetServiceOwner, get_service_owner),
]}


class LimitExceeded(RuntimeError):
    pass


@dataclass
class Limits:
    """Hard per-incident limits, read from the environment when a Limits is created."""
    max_tool_calls: int = field(default_factory=lambda: env_int("TG_AGENT_MAX_TOOL_CALLS", 20))
    max_tokens: int = field(default_factory=lambda: env_int("TG_AGENT_MAX_TOKENS", 80000))
    max_seconds: float = field(default_factory=lambda: env_float("TG_AGENT_MAX_SECONDS", 180.0))


def fallback_limits() -> Limits:
    """Budget of the deterministic fallback after an LLM failure (it makes about 11 calls)."""
    return Limits(max_tool_calls=env_int("TG_AGENT_FALLBACK_MAX_TOOL_CALLS", 12),
                  max_tokens=10**9,
                  max_seconds=env_float("TG_AGENT_FALLBACK_MAX_SECONDS", 90.0))


@dataclass
class Toolbox:
    """Runs tools for one incident: validates input, enforces limits, audits, keeps evidence."""
    backend: object
    store: object
    incident_id: str
    alert: dict
    limits: Limits = field(default_factory=Limits)
    evidence: dict[str, dict] = field(default_factory=dict)
    calls: int = 0
    tokens: int = 0
    step: int = 0
    started: float = field(default_factory=time.monotonic)
    ctx: dict = field(default_factory=dict)

    def __post_init__(self):
        self.ctx["alert"] = self.alert

    def check_limits(self) -> None:
        if self.calls >= self.limits.max_tool_calls:
            raise LimitExceeded(f"tool-call limit {self.limits.max_tool_calls} reached")
        if self.tokens >= self.limits.max_tokens:
            raise LimitExceeded(f"token limit {self.limits.max_tokens} reached")
        if time.monotonic() - self.started >= self.limits.max_seconds:
            raise LimitExceeded(f"time limit {self.limits.max_seconds}s reached")

    def audit(self, kind: str, payload) -> None:
        self.step += 1
        self.store.audit(self.incident_id, self.step, kind, payload)

    def call(self, name: str, args: dict) -> dict:
        """Run one tool. Errors come back as {"error": ...} (the agent can carry on)."""
        self.check_limits()
        self.calls += 1
        self.audit("tool_call", {"tool": name, "args": args})
        tool = TOOLS.get(name)
        if tool is None:
            out = {"error": f"unknown tool {name}"}
        else:
            try:
                parsed = tool.model.model_validate(args)
                res, ev = tool.fn(self.backend, self.ctx, parsed)
                for e in ev:
                    self.evidence[e["id"]] = e
                out = {"result": res, "evidence_ids": [e["id"] for e in ev]}
            except ValidationError as e:
                out = {"error": f"invalid arguments: {e.errors(include_url=False)}"}
            except Exception as e:
                out = {"error": f"{type(e).__name__}: {e}"[:500]}
        self.audit("tool_result", {"tool": name, **out})
        return out


def tool_specs() -> list[dict]:
    """Tool definitions for the Anthropic Messages API (strict JSON schemas)."""
    from traceguard.agent.brief import _strict_schema

    return [{"name": t.name, "description": t.description, "strict": True,
             "input_schema": _strict_schema(t.model.model_json_schema())}
            for t in TOOLS.values()]
