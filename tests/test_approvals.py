"""Approval state machine: at-most-once execution, idempotent repeats, identity, expiry,
stuck executions, the kubectl allow-list and the read/write split of LiveBackend.
DB tests run on SQLite and, when TG_TEST_DATABASE_URL is set, on PostgreSQL."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time

import pytest
from test_db import db_url, pg_url, store  # noqa: F401  (fixtures)

from traceguard.agent import approvals, worker
from traceguard.agent.approvals import ExecutionTimeout, NotAllowed, check_write_command
from traceguard.agent.store import Store
from traceguard.agent.tools import (
    KubectlNotInstalled,
    Limits,
    LiveBackend,
    fallback_limits,
    safe_regex,
)
from traceguard.auth import Principal

SVC = "cartservice"
OPERATOR = Principal("op-1", "Olivia Operator", frozenset({"operator"}), "oidc")
OTHER = Principal("op-2", "Oscar Operator", frozenset({"operator"}), "oidc")


class FakeKube:
    """Stands in for LiveBackend's mutating kubectl: records writes, can be slow or fail."""

    def __init__(self, delay: float = 0.0, error: Exception | None = None):
        self.delay, self.error = delay, error
        self.writes: list[tuple[list[str], str | None]] = []
        self.lock = threading.Lock()

    def kubectl_write(self, args, namespace=None, timeout=None):
        with self.lock:
            self.writes.append((list(args), namespace))
        time.sleep(self.delay)
        if self.error:
            raise self.error
        return f"deployment.apps/{SVC} scaled"


def new_approval(s: Store, replicas: int = 2, iid: str = "inc-a") -> dict:
    s.open_incident(iid, {})
    return approvals.request(s, iid, "scale_service", {"service": SVC, "replicas": replicas},
                             "latency")


# ------------------------------------------------------------------ at most once
def test_two_concurrent_approvals_execute_once(db_url):  # noqa: F811
    replicas = [Store(db_url, migrate=True), Store(db_url, migrate=False)]  # two replicas
    try:
        a = new_approval(replicas[0])
        kube = FakeKube(delay=0.3)
        barrier = threading.Barrier(2)
        results: list = [None, None]

        def approve(i, who):
            barrier.wait()
            results[i] = approvals.decide(replicas[i], a["id"], "approve", who, kube)

        threads = [threading.Thread(target=approve, args=(0, OPERATOR)),
                   threading.Thread(target=approve, args=(1, OTHER))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert len(kube.writes) == 1  # exactly one kubectl call
        assert sorted(o for _, o in results) == ["changed", "repeat"]
        final = replicas[0].approval(a["id"])
        assert final["status"] == "succeeded" and final["result"]["output"]
        decisions = [r for r in replicas[0].audit_trail("inc-a")
                     if r["kind"] == "approval_decision"]
        assert len(decisions) == 1  # only the winning decision is audited
    finally:
        for s in replicas:
            s.close()


def test_repeated_approve_returns_the_same_result(store):  # noqa: F811
    a = new_approval(store)
    kube = FakeKube()
    first, o1 = approvals.decide(store, a["id"], "approve", OPERATOR, kube)
    second, o2 = approvals.decide(store, a["id"], "approve", OPERATOR, kube)
    assert (o1, o2) == ("changed", "repeat")
    assert first == second and first["status"] == "succeeded"
    assert len(kube.writes) == 1
    assert kube.writes[0] == (["scale", f"deploy/{SVC}", "--replicas=2"], "default")
    assert first["result"]["command"] == ["kubectl", "-n", "default", "scale", f"deploy/{SVC}",
                                          "--replicas=2"]
    # reject after approve is a conflict, nothing changes
    row, outcome = approvals.decide(store, a["id"], "reject", OPERATOR, kube)
    assert outcome == "conflict" and row["status"] == "succeeded"


def test_audit_identity_is_the_principal(store):  # noqa: F811
    a = new_approval(store)
    approvals.decide(store, a["id"], "approve", OPERATOR, FakeKube(), note="looks right")
    row = store.approval(a["id"])
    assert row["decided_by"] == "Olivia Operator" and row["decided_by_subject"] == "op-1"
    assert row["decision_note"] == "looks right"
    trail = {r["kind"]: r for r in store.audit_trail("inc-a")}
    for kind in ("approval_decision", "approval_executed"):
        assert trail[kind]["actor_subject"] == "op-1"
        assert trail[kind]["actor_name"] == "Olivia Operator"
    assert trail["approval_decision"]["payload"]["by"] == "Olivia Operator"


def test_reject_never_executes(store):  # noqa: F811
    a = new_approval(store)
    kube = FakeKube()
    row, outcome = approvals.decide(store, a["id"], "reject", OPERATOR, kube)
    assert outcome == "changed" and row["status"] == "rejected" and kube.writes == []
    row, outcome = approvals.decide(store, a["id"], "approve", OPERATOR, kube)
    assert outcome == "conflict" and kube.writes == []


# ------------------------------------------------------------------ failures and timeouts
def test_timeout_is_unknown_and_never_retried(store):  # noqa: F811
    a = new_approval(store)
    kube = FakeKube(error=ExecutionTimeout("kubectl scale did not finish within 20s"))
    row, _ = approvals.decide(store, a["id"], "approve", OPERATOR, kube)
    assert row["status"] == "unknown" and "check the cluster" in row["result"]["note"]
    row, outcome = approvals.decide(store, a["id"], "approve", OPERATOR, kube)
    assert outcome == "repeat" and len(kube.writes) == 1


def test_failure_is_recorded(store):  # noqa: F811
    a = new_approval(store)
    row, _ = approvals.decide(store, a["id"], "approve", OPERATOR,
                              FakeKube(error=RuntimeError("forbidden")))
    assert row["status"] == "failed" and "forbidden" in row["result"]["error"]


def test_stuck_executing_becomes_unknown(store):  # noqa: F811
    a = new_approval(store)
    assert store.decide(a["id"], True, OPERATOR)
    assert store.claim_for_execution(a["id"], "replica-that-crashed")
    now = time.time()
    worker.tick(store, now=now + 10)  # not stuck yet
    assert store.approval(a["id"])["status"] == "executing"
    events = worker.tick(store, now=now + approvals.exec_timeout_s() + 1)
    assert {"event": "approval_unknown", "approval_id": a["id"]} in events
    row = store.approval(a["id"])
    assert row["status"] == "unknown" and "check the cluster" in row["result"]["error"]
    assert not store.finish_execution(a["id"], True, {})  # a late finish cannot overwrite it


# ------------------------------------------------------------------ expiry and re-proposal
def test_pending_approval_expires_after_ttl(store, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TG_APPROVAL_TTL_S", "60")
    a = new_approval(store)
    store.db.execute("UPDATE approvals SET requested_at=? WHERE id=?", (time.time() - 61,
                                                                        a["id"]))
    kube = FakeKube()
    row, outcome = approvals.decide(store, a["id"], "approve", OPERATOR, kube)
    assert row["status"] == "expired" and outcome == "conflict" and kube.writes == []
    assert any(r["kind"] == "approval_expired" for r in store.audit_trail("inc-a"))


def test_ticker_expires_old_and_resolved_incident_approvals(store, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TG_APPROVAL_TTL_S", "3600")
    old = new_approval(store, iid="inc-old")
    resolved = new_approval(store, iid="inc-done")
    fresh = new_approval(store, iid="inc-live")
    store.close_incident("inc-done")
    now = time.time()
    store.db.execute("UPDATE approvals SET requested_at=? WHERE id=?", (now - 4000, old["id"]))
    events = worker.tick(store, now=now)
    expired = {e["approval_id"] for e in events if e["event"] == "approval_expired"}
    assert expired == {old["id"], resolved["id"]}
    assert store.approval(fresh["id"])["status"] == "pending"


@pytest.mark.parametrize("final", ["failed", "unknown", "expired"])
def test_terminal_states_allow_reproposal(store, final):  # noqa: F811
    a = new_approval(store)
    store.db.execute("UPDATE approvals SET status=? WHERE id=?", (final, a["id"]))
    b = new_approval(store)
    assert b["id"] != a["id"] and b["attempt"] == 2 and b["status"] == "pending"
    assert new_approval(store)["id"] == b["id"]  # the new pending one blocks a third


@pytest.mark.parametrize("state", ["pending", "approved", "executing", "succeeded", "rejected"])
def test_active_or_decided_states_block_reproposal(store, state):  # noqa: F811
    a = new_approval(store)
    store.db.execute("UPDATE approvals SET status=? WHERE id=?", (state, a["id"]))
    assert new_approval(store)["id"] == a["id"]


# ------------------------------------------------------------------ allow-list
@pytest.mark.parametrize("argv,ns", [
    (["delete", f"deployment/{SVC}"], "default"),
    (["scale", f"deployment/{SVC}", "--replicas=0"], "default"),
    (["scale", f"deployment/{SVC}", "--replicas=11"], "default"),
    (["scale", f"deployment/{SVC}", "--replicas=2", "--all"], "default"),
    (["scale", "deployment/not-a-service", "--replicas=2"], "default"),
    (["scale", f"statefulset/{SVC}", "--replicas=2"], "default"),
    (["scale", f"deployment/{SVC}", "--replicas=2"], "kube-system"),
    (["rollout", "restart", f"deployment/{SVC}"], "default"),
    (["rollout", "undo", f"deployment/{SVC}", "--to-revision=0"], "default"),
    (["apply", "-f", "x.yaml"], "default"),
])
def test_allow_list_rejects(argv, ns):
    with pytest.raises(NotAllowed):
        check_write_command(argv, ns)


def test_allow_list_accepts_and_follows_env(monkeypatch):
    check_write_command(["scale", f"deployment/{SVC}", "--replicas=10"], "default")
    check_write_command(["rollout", "undo", f"deploy/{SVC}", "--to-revision=3"], "default")
    monkeypatch.setenv("TG_ACTION_NAMESPACES", "shop, staging-shop")
    monkeypatch.setenv("TG_MAX_SCALE_REPLICAS", "4")
    check_write_command(["scale", f"deploy/{SVC}", "--replicas=4"], "staging-shop")
    for argv, ns in ((["scale", f"deploy/{SVC}", "--replicas=5"], "shop"),
                     (["scale", f"deploy/{SVC}", "--replicas=2"], "default")):
        with pytest.raises(NotAllowed):
            check_write_command(argv, ns)
    assert approvals.validate("scale_service", {"service": SVC, "replicas": 5})


def test_execution_outside_allowed_namespace_fails_without_kubectl(store, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TG_NAMESPACE", "kube-system")
    a = new_approval(store)
    monkeypatch.delenv("TG_NAMESPACE")
    kube = FakeKube()
    row, _ = approvals.decide(store, a["id"], "approve", OPERATOR, kube)
    assert row["status"] == "failed" and "TG_ACTION_NAMESPACES" in row["result"]["error"]
    assert kube.writes == []


# ------------------------------------------------------------------ LiveBackend kubectl split
@pytest.fixture
def kubectl_present(monkeypatch):
    """These tests fake subprocess.run, so pretend the binary exists."""
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: f"/usr/bin/{name}")


class FakeRun:
    def __init__(self, outcome=None):
        self.calls: list[list[str]] = []
        self.outcome = outcome

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        rc = 1 if self.outcome == "fail" else 0
        return subprocess.CompletedProcess(cmd, rc, stdout="ok", stderr="boom")


def test_read_kubectl_refuses_write_verbs(monkeypatch, kubectl_present):
    run = FakeRun()
    monkeypatch.setattr(subprocess, "run", run)
    b = LiveBackend()
    for verb in ("scale", "delete", "apply", "exec", "patch", "rollout"):
        with pytest.raises(PermissionError):
            b.kubectl([verb, "x"])
    assert b.kubectl(["get", "pods"]) == "ok" and run.calls[-1][-2:] == ["get", "pods"]
    assert run.calls == [run.calls[-1]]  # nothing else was run


def test_write_is_not_retried_and_has_its_own_breaker(monkeypatch, kubectl_present):
    run = FakeRun(subprocess.TimeoutExpired("kubectl", 20))
    monkeypatch.setattr(subprocess, "run", run)
    b = LiveBackend()
    with pytest.raises(ExecutionTimeout):
        b.kubectl_write(["scale", f"deploy/{SVC}", "--replicas=2"], namespace="default")
    assert len(run.calls) == 1  # no retry for a mutating call
    run.outcome = "fail"
    for _ in range(3):  # three failing reads open the read breaker ...
        with pytest.raises(RuntimeError):
            b.kubectl(["get", "pods"])
    assert b.breakers["kubectl"].state == "open"
    run.outcome = None
    out = b.kubectl_write(["scale", f"deploy/{SVC}", "--replicas=2"], namespace="default")
    assert out == "ok"  # ... but an approved action still runs
    with pytest.raises(NotAllowed):
        b.kubectl_write(["delete", f"deploy/{SVC}"], namespace="default")


def test_kube_context_and_binary_from_env(monkeypatch, kubectl_present):
    run = FakeRun()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("TG_KUBECTL", "/opt/bin/kubectl")
    monkeypatch.delenv("TG_KUBE_CONTEXT", raising=False)
    monkeypatch.setenv("TG_ENV", "dev")
    LiveBackend().kubectl(["get", "pods"])
    assert run.calls[-1][:3] == ["/opt/bin/kubectl", "--context", "kind-traceguard"]
    monkeypatch.setenv("TG_ENV", "prod")  # in-cluster: no --context, service-account creds
    LiveBackend().kubectl(["get", "pods"])
    assert run.calls[-1][:3] == ["/opt/bin/kubectl", "-n", "default"]


def test_missing_kubectl_is_a_clear_error_not_a_retry_loop(monkeypatch):
    """The image ships without kubectl: reads and approved writes say so, run nothing, and do
    not feed the circuit breakers."""
    run = FakeRun()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    b = LiveBackend()
    for _ in range(5):  # more than the breaker threshold: still the same clear message
        with pytest.raises(KubectlNotInstalled, match="not installed in this image"):
            b.kubectl(["get", "pods"])
    with pytest.raises(KubectlNotInstalled, match="approved scale/rollback actions"):
        b.kubectl_write(["scale", f"deploy/{SVC}", "--replicas=2"], namespace="default")
    assert run.calls == [] and b.breakers == {}
    with pytest.raises(NotAllowed):  # the allow-list is still checked first
        b.kubectl_write(["delete", f"deploy/{SVC}"], namespace="default")
    with pytest.raises(PermissionError):  # and so is the read-only verb check
        b.kubectl(["delete", "pods"])


def test_tools_report_missing_kubectl_as_unavailable_evidence(monkeypatch):
    from traceguard.agent.tools import Toolbox

    class FakeStore:
        def audit(self, *a, **k):
            pass

    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    box = Toolbox(backend=LiveBackend(), store=FakeStore(), incident_id="inc-1", alert={})
    for tool, args in (("list_recent_deploys", {"minutes": 60}),
                       ("list_config_changes", {"minutes": 60}),
                       ("search_logs", {"service": SVC, "minutes": 10})):
        out = box.call(tool, args)
        assert out["error"].startswith("KubectlNotInstalled: kubectl"), (tool, out)
        assert "evidence_ids" not in out  # nothing is cited for evidence that was not gathered


# ------------------------------------------------------------------ limits and regex bounds
@pytest.mark.parametrize("pattern", ["(a+)+$", "(\\w*)*", "(x|y+){2,}", "(a)\\1", "[", "x" * 201])
def test_unsafe_or_invalid_regex_is_refused(pattern):
    with pytest.raises(ValueError):
        safe_regex(pattern)


def test_default_log_pattern_is_allowed():
    assert safe_regex("error|exception|timeout|fail|refused|unavailable").search("a TIMEOUT")


def test_limits_are_read_when_created(monkeypatch):
    monkeypatch.setenv("TG_AGENT_MAX_TOOL_CALLS", "7")
    monkeypatch.setenv("TG_AGENT_FALLBACK_MAX_TOOL_CALLS", "5")
    monkeypatch.setenv("TG_AGENT_FALLBACK_MAX_SECONDS", "30")
    assert Limits().max_tool_calls == 7 and Limits(3, 10, 1.0).max_tool_calls == 3
    fb = fallback_limits()
    assert (fb.max_tool_calls, fb.max_seconds) == (5, 30.0)
