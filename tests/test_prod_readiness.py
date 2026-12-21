"""Tests for the read-only production readiness gate (no cluster, no network)."""

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("prod_readiness",
                                               ROOT / "scripts" / "prod_readiness.py")
pr = importlib.util.module_from_spec(_spec)
sys.modules["prod_readiness"] = pr
_spec.loader.exec_module(pr)


# ---------------------------------------------------------------- local cluster detection


@pytest.mark.parametrize("name", ["kind-traceguard", "kind-private-relay", "docker-desktop",
                                  "minikube", "rancher-desktop", "k3d-dev", "colima", "orbstack"])
def test_local_context_names(name):
    assert pr.is_local_name(name)


@pytest.mark.parametrize("name", ["prod-eu", "gke_project_europe-west1_prod", "arn:aws:eks:x"])
def test_remote_context_names(name):
    assert not pr.is_local_name(name)


@pytest.mark.parametrize("server", [
    "https://127.0.0.1:6443", "https://127.4.5.6:443", "https://localhost:6443",
    "https://[::1]:6443", "https://0.0.0.0:6443", "https://host.docker.internal:6443",
    "https://kubernetes.docker.internal:6443", "https://api.cluster.localhost",
    "https://localhost.:6443", "https://[::ffff:127.0.0.1]:6443"])
def test_local_servers(server):
    assert pr.is_local_server(server)


def test_resolves_to_local_uses_dns(monkeypatch):
    def fake_getaddrinfo(host, port):
        table = {"127.0.0.1.nip.io": "127.0.0.1", "127.1": "127.0.0.1",
                 "api.example.com": "203.0.113.7"}
        if host not in table:
            raise OSError("no such host")
        return [(2, 1, 6, "", (table[host], 0))]

    monkeypatch.setattr(pr.socket, "getaddrinfo", fake_getaddrinfo)
    assert pr.resolves_to_local("127.0.0.1.nip.io")
    assert pr.resolves_to_local("127.1")
    assert not pr.resolves_to_local("api.example.com")
    assert not pr.resolves_to_local("unresolvable.invalid")


class _Args:
    def __init__(self, **kw):
        self.context, self.expect_server, self.expect_cluster_uid = "prod", "", ""
        self.namespace = "traceguard-prod"
        self.__dict__.update(kw)


KUBECONFIG_JSON = ('{"contexts": [{"name": "prod", "context": {"cluster": "c1"}}],'
                   ' "clusters": [{"name": "c1", "cluster": {"server": "https://203.0.113.7"}}]}')


@pytest.mark.parametrize("expect_server", ["", "https://other.example.com"])
def test_unverified_cluster_is_never_contacted(monkeypatch, capsys, expect_server):
    calls = []

    def fake_run(args, timeout=60):
        calls.append(args)
        return pr.Result(0, KUBECONFIG_JSON, "")

    monkeypatch.setattr(pr, "run", fake_run)
    rep = pr.Report()
    assert pr.check_cluster(rep, "kubectl", _Args(expect_server=expect_server)) is False
    assert rep.blockers
    assert all(c[1:3] == ["config", "view"] for c in calls)   # no version/get/secret calls


def test_matching_expect_server_contacts_cluster(monkeypatch):
    calls = []

    def fake_run(args, timeout=60):
        calls.append(args)
        if "config" in args:
            return pr.Result(0, KUBECONFIG_JSON, "")
        if "version" in args:
            return pr.Result(0, '{"serverVersion": {"gitVersion": "v1.31.0"}}', "")
        return pr.Result(0, "uid-1", "")

    monkeypatch.setattr(pr, "run", fake_run)
    monkeypatch.setattr(pr, "resolves_to_local", lambda host: False)
    rep = pr.Report()
    args = _Args(expect_server="https://203.0.113.7", expect_cluster_uid="uid-1")
    assert pr.check_cluster(rep, "kubectl", args) is True
    assert rep.blockers == []


@pytest.mark.parametrize("server", ["https://10.0.0.5:6443", "https://api.prod.example.com",
                                    "https://example.invalid", ""])
def test_remote_servers(server):
    assert not pr.is_local_server(server)


def test_resolve_context_reads_only_contexts_and_clusters():
    config = {
        "contexts": [{"name": "prod", "context": {"cluster": "c1", "user": "u1"}}],
        "clusters": [{"name": "c1", "cluster": {"server": "https://api.example.com"}}],
        "users": [{"name": "u1", "user": {"token": "REDACTED"}}],
    }
    assert pr.resolve_context(config, "prod") == ("c1", "https://api.example.com")
    assert pr.resolve_context(config, "missing") is None


# ---------------------------------------------------------------- credential scanner

SECRET_FIXTURE = """\
# password: commented-out lines are ignored
kafka:
  sasl:
    existingSecret: traceguard-kafka
    passwordKey: password
  password: hunter2-literal
ingress:
  tls:
    secretName: traceguard-tls
database: postgresql://app:s3cretpw@db.example.com:5432/tg
apiToken: ""
key: |
  -----BEGIN RSA PRIVATE KEY-----
aws: AKIAABCDEFGHIJKLMNOP
pull: .dockerconfigjson
"""


def test_scanner_reports_line_numbers_and_rules():
    hits = pr.scan_text(SECRET_FIXTURE)
    assert (6, "secret-like-key-with-literal-value") in hits
    assert (10, "url-with-password") in hits
    assert (13, "pem-block") in hits
    assert (14, "aws-access-key") in hits
    assert (15, "dockerconfigjson") in hits
    flagged_lines = {n for n, _ in hits}
    assert not flagged_lines & {1, 4, 5, 9, 11}  # comments, references and empty values


def test_scanner_never_returns_matched_content():
    hits = pr.scan_text(SECRET_FIXTURE)
    dumped = repr(hits)
    for secret in ("hunter2", "s3cretpw", "AKIAABCDEFGHIJKLMNOP", "BEGIN RSA"):
        assert secret not in dumped
    assert all(isinstance(n, int) and isinstance(rule, str) for n, rule in hits)


@pytest.mark.parametrize("text", [
    "anthropicApiKey: some-literal",
    "llmApiKey: abc",
    "privateKey: abc",
    "auth: {password: x}",
    "extraEnv:\n  - name: ANTHROPIC_API_KEY\n    value: literal-value",
    "extraEnv: [{name: TG_KAFKA_SASL_PASSWORD, value: p}]",
    "extraEnv:\n  - value: p\n    name: DB_PASSWORD",            # order does not matter
    'jaas: org.apache.kafka.common.security.plain.PlainLoginModule required password="p";',
    "note: sk-ant-abcdefghijklmnop",
    "gh: ghp_abcdefghijklmnopqrstuvwxyz",
    "slack: xoxb-1234567890-abcdef",
    "jwt: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0",
    "kafka:\n  sasl:\n    passwordKey: 'not a key name!'",    # reference field with odd value
    "  password: hunter2\n bad: [unclosed",                   # invalid YAML: line fallback
])
def test_scanner_flags_literal_credentials(text):
    assert pr.scan_text(text), text


@pytest.mark.parametrize("text", [
    "kafka:\n  sasl:\n    existingSecret: traceguard-kafka\n    usernameKey: username\n"
    "    passwordKey: password",
    "agent:\n  llm:\n    existingSecret: tg-llm\n    key: anthropic-api-key",
    "extraEnv:\n  - name: ANTHROPIC_API_KEY\n    valueFrom: {secretKeyRef: {name: s, key: k}}",
    "extraEnv: [{name: TG_KAFKA_SASL_PASSWORD_FILE, value: /etc/kafka/password}]",
    "extraEnv: [{name: TG_LOG_LEVEL, value: info}]",
    "imagePullSecrets: []\napiToken: ''\npassword: null",
    "task-runner: tasks-are-fine",
])
def test_scanner_accepts_references_and_harmless_values(text):
    assert pr.scan_text(text) == [], text


def test_scanner_never_leaks_new_rules():
    text = ("anthropicApiKey: sk-ant-SECRETVALUE123\n"
            "extraEnv: [{name: DB_PASSWORD, value: hunter2}]\n")
    dumped = repr(pr.scan_text(text))
    assert "SECRETVALUE" not in dumped and "hunter2" not in dumped


def test_example_values_have_no_credential_findings():
    text = (ROOT / "deploy" / "helm" / "traceguard" / "values-prod.example.yaml").read_text(
        encoding="utf-8")
    assert pr.scan_text(text) == []


def test_first_error_line_withholds_credentials():
    msg = pr.first_error_line("Error: bad value postgresql://u:pw@host/db\nmore")
    assert "pw@" not in msg and "withheld" in msg


# ---------------------------------------------------------------- image rules


@pytest.mark.parametrize("ref", [
    "registry.example.com/tg/traceguard:1.2.3",
    "registry.example.com:5000/traceguard:1.2.3",
    "ghcr.io/org/traceguard@sha256:" + "a" * 64,
    "quay.io/oauth2-proxy/oauth2-proxy:v7.15.6@sha256:" + "c" * 64,
])
def test_good_images(ref):
    assert pr.image_problems(ref) == []


@pytest.mark.parametrize("ref, reason", [
    ("traceguard:1.0", "no explicit registry"),
    ("otel/opentelemetry-collector-contrib:0.115.1", "no explicit registry"),
    ("localhost:5000/traceguard:1.0", "localhost registry"),
    ("[::1]:5000/x/y:1", "localhost registry"),
    ("host.docker.internal:5000/x:1", "localhost registry"),
    ("0.0.0.0:5000/x:1", "localhost registry"),
    ("127.0.0.1:5000/x:1", "localhost registry"),
    ("registry.localhost/x:1", "localhost registry"),
    ("kind-registry:5000/x:1", "single-label registry host"),
    ("k3d-registry:5000/x:1", "single-label registry host"),
    ("registry.example.com/traceguard:latest", "not a pinned version"),
    ("registry.example.com/traceguard:local", "not a pinned version"),
    ("registry.example.com/traceguard", "not a pinned version"),
    ("x.invalid/traceguard:1.0", ".invalid"),
    ("__REPLACE_ME__/traceguard:1.0", "__REPLACE_ME__"),
    ("registry.example.com/traceguard@sha256:short", "digest"),
])
def test_bad_images(ref, reason):
    assert any(reason in p for p in pr.image_problems(ref))


@pytest.mark.parametrize("ref, host", [
    ("[::1]:5000/x/y:1", "::1"), ("r.example.com:5000/x:1", "r.example.com"),
    ("ghcr.io/o/x@sha256:" + "a" * 64, "ghcr.io"), ("traceguard:1.0", "")])
def test_registry_host(ref, host):
    assert pr.registry_host(ref) == host


# ---------------------------------------------------------------- secret requirements

RENDER_FIXTURE = """\
apiVersion: apps/v1
kind: Deployment
metadata: {name: tg-api}
spec:
  template:
    spec:
      imagePullSecrets: [{name: regcred}]
      initContainers:
        - name: init
          image: r.example.com/init:1
          env:
            - name: A
              valueFrom: {secretKeyRef: {name: opt-secret, key: a, optional: true}}
      containers:
        - name: api
          image: r.example.com/tg:1
          env:
            - name: KAFKA_USER
              valueFrom: {secretKeyRef: {name: traceguard-kafka, key: username}}
            - name: PLAIN
              value: x
      volumes:
        - name: sasl
          secret:
            secretName: traceguard-kafka
            items: [{key: password, path: password}]
        - name: whole
          secret: {secretName: whole-secret}
        - name: proj
          projected:
            sources:
              - secret: {name: projected-secret, items: [{key: ca.crt, path: ca.crt}]}
---
apiVersion: batch/v1
kind: Job
metadata:
  name: tg-migrate
  annotations: {helm.sh/hook: pre-install}
spec:
  template:
    spec:
      containers:
        - name: migrate
          image: r.example.com/tg:1
      volumes:
        - name: db
          secret: {secretName: traceguard-postgres, items: [{key: url, path: url}]}
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: tg}
spec:
  tls: [{hosts: [tg.example.com], secretName: traceguard-tls}]
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: tg-managed
  annotations: {cert-manager.io/cluster-issuer: letsencrypt}
spec:
  tls: [{hosts: [tg2.example.com], secretName: managed-tls}]
"""


def _needs():
    return pr.required_secrets(list(yaml.safe_load_all(RENDER_FIXTURE)))


def test_secret_requirements_from_render():
    needs = _needs()
    assert set(needs) == {"regcred", "opt-secret", "traceguard-kafka", "whole-secret",
                          "projected-secret", "traceguard-postgres", "traceguard-tls",
                          "managed-tls"}
    assert needs["traceguard-kafka"].keys == {"username", "password"}
    assert not needs["traceguard-kafka"].optional
    assert needs["opt-secret"].optional
    assert needs["whole-secret"].any_keys
    assert needs["projected-secret"].keys == {"ca.crt"}
    assert needs["traceguard-postgres"].keys == {"url"}          # from the hook Job
    assert needs["regcred"].type == "kubernetes.io/dockerconfigjson"
    assert needs["regcred"].keys == {".dockerconfigjson"}
    assert needs["traceguard-tls"].type == "kubernetes.io/tls"
    assert needs["traceguard-tls"].keys == {"tls.crt", "tls.key"}
    assert not needs["traceguard-tls"].cert_manager
    assert needs["managed-tls"].cert_manager


def test_rendered_images_include_init_and_hook_containers():
    images = pr.rendered_images(list(yaml.safe_load_all(RENDER_FIXTURE)))
    assert {img for _, img, _ in images} == {"r.example.com/init:1", "r.example.com/tg:1"}
    assert any(where == "Job/tg-migrate" for where, _, _ in images)


def test_parse_secret_listing():
    assert pr.parse_secret_listing("Opaque password username") == (
        "Opaque", {"password", "username"})
    assert pr.parse_secret_listing("kubernetes.io/tls tls.crt tls.key\n") == (
        "kubernetes.io/tls", {"tls.crt", "tls.key"})
    assert pr.parse_secret_listing("Opaque") == ("Opaque", set())
    assert pr.parse_secret_listing("") == ("", set())


# ---------------------------------------------------------------- settings


def _good_settings():
    return {"source": "test", "auth_mode": "oidc", "issuer": "https://idp.example.com",
            "audience": "tg", "kafka_protocol": "SASL_SSL", "kafka_allow_plaintext": False,
            "kafka_bootstrap": "k.example.com:9093", "cors": "https://tg.example.com",
            "ingress_enabled": True, "ingress_host": "tg.example.com", "ingress_tls": True,
            "allow_actions": False}


def test_settings_good():
    assert pr.settings_problems(_good_settings()) == []


@pytest.mark.parametrize("change, reason", [
    ({"auth_mode": "none"}, "not oidc"),
    ({"issuer": "http://idp.example.com"}, "https://"),
    ({"kafka_protocol": "PLAINTEXT"}, "SSL or SASL_SSL"),
    ({"kafka_allow_plaintext": True}, "allowPlaintext"),
    ({"cors": "http://tg.example.com"}, "https:// origins only"),
    ({"cors": "https://other.example.com"}, "does not include"),
    ({"allow_actions": True}, "allowActions"),
    ({"ingress_tls": False}, "ingress"),
])
def test_settings_problems(change, reason):
    assert any(reason in p for p in pr.settings_problems({**_good_settings(), **change}))


OVERRIDE_FIXTURE = """\
apiVersion: apps/v1
kind: Deployment
metadata: {name: tg-api}
spec:
  template:
    spec:
      containers:
        - name: api
          image: r.example.com/tg:1
          env:
            - {name: TG_ENV, value: prod}
            - {name: TG_AUTH_MODE, value: oidc}
            - {name: TG_KAFKA_SECURITY_PROTOCOL, value: SASL_SSL}
            - {name: TG_KAFKA_ALLOW_PLAINTEXT, value: "false"}
            - {name: TG_AUTH_MODE, value: none}
            - {name: TG_KAFKA_ALLOW_PLAINTEXT, value: "true"}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: tg-agent}
spec:
  template:
    spec:
      containers:
        - name: agent
          image: r.example.com/tg:1
          env:
            - {name: TG_ENV, value: prod}
            - {name: TG_KAFKA_SECURITY_PROTOCOL, value: PLAINTEXT}
"""


def test_last_env_entry_wins_and_duplicates_are_reported():
    docs = list(yaml.safe_load_all(OVERRIDE_FIXTURE))
    assert pr.single_env_value(docs, "TG_AUTH_MODE") == "none"
    assert pr.duplicate_env_names(docs) == [
        ("Deployment/tg-api/api", "TG_AUTH_MODE"),
        ("Deployment/tg-api/api", "TG_KAFKA_ALLOW_PLAINTEXT")]
    settings = pr.settings_from_render(docs, {})
    assert settings["auth_mode"] == "none"
    assert settings["kafka_allow_plaintext"] is True
    assert settings["conflicts"] == ["TG_KAFKA_SECURITY_PROTOCOL"]
    problems = pr.settings_problems(settings)
    assert any("not oidc" in p for p in problems)
    assert any("allowPlaintext" in p for p in problems)
    assert any("disagree" in p and "TG_KAFKA_SECURITY_PROTOCOL" in p for p in problems)


def test_values_file_in_another_git_repo_is_checked(tmp_path):
    if pr.run(["git", "--version"]).rc != 0:
        pytest.skip("git not installed")
    pr.run(["git", "init", "-q", str(tmp_path)])
    values = tmp_path / "values-prod.yaml"
    values.write_text("x: 1\n", encoding="utf-8")
    rep = pr.Report()
    pr.check_git_status(rep, values)
    assert "NOT ignored by Git" in rep.blockers

    (tmp_path / ".gitignore").write_text("values-prod.yaml\n", encoding="utf-8")
    rep = pr.Report()
    pr.check_git_status(rep, values)
    assert rep.blockers == []


def test_values_file_outside_any_work_tree(monkeypatch, capsys):
    # Simulated: on some machines every temp folder sits inside a Git work tree.
    monkeypatch.setattr(pr, "run", lambda args, timeout=60: pr.Result(128, "", "not a repo"))
    rep = pr.Report()
    pr.check_git_status(rep, Path("/somewhere/values.yaml"))
    assert rep.blockers == []
    assert "outside any Git work tree" in capsys.readouterr().out


def test_split_host_port():
    assert pr.split_host_port("k.example.com:9093") == ("k.example.com", 9093)
    assert pr.split_host_port("[::1]:9093") == ("::1", 9093)
    assert pr.split_host_port("nohost") is None


# ---------------------------------------------------------------- end to end


@pytest.mark.skipif(pr.find_tool("helm", "TG_HELM") is None, reason="helm not installed")
def test_main_blocks_example_values(capsys):
    values = ROOT / "deploy" / "helm" / "traceguard" / "values-prod.example.yaml"
    code = pr.main(["--skip-network", "--values", str(values)])
    out = capsys.readouterr().out
    assert code == 1
    assert "still contains the production placeholder" in out
    assert "no --context given" in out
    assert pr.CLOSING in out


def test_placeholder_paths_ignore_comments_and_name_keys():
    data = yaml.safe_load(
        "# replace every __REPLACE_ME__ value\n"
        "image:\n  repository: registry.example.com/traceguard  # was __REPLACE_ME__\n"
        "  tag: '__REPLACE_ME__'\n"
        "ingress:\n  hosts: [ok.example.com, __REPLACE_ME__]\n")
    assert pr.placeholder_paths(data) == ["image.tag", "ingress.hosts[1]"]
    assert pr.placeholder_paths({"a": {"b": "done"}}) == []
