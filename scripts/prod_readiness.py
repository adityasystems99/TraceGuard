"""READ-ONLY production readiness gate for the TraceGuard Helm chart.

It changes nothing: no apply, install, push or port-forward. It never prints secret values:
Secrets are inspected only through a go-template that lists their type and key names, and the
private values file is scanned for credential-looking lines whose line number and rule (never
their content) are reported.

    python scripts/prod_readiness.py --context NAME --expect-server URL \
        [--expect-cluster-uid UID] [--namespace traceguard-prod] \
        [--values deploy/helm/traceguard/values-prod.yaml] [--release traceguard] [--skip-network]

Exit codes: 0 = every gate check passed, 1 = blocked, 2 = the checker itself failed.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
CHART = REPO / "deploy" / "helm" / "traceguard"
DEFAULT_VALUES = CHART / "values-prod.yaml"
PLACEHOLDER = "__REPLACE_ME__"
ALLOW_ACTIONS_MESSAGE = "agent.rbac.allowActions must be false in prod"
CLOSING = ("A passing preflight is a gate before an approved deployment, "
           "not evidence of a healthy production release.")

LOCAL_NAME_PREFIXES = ("kind-", "docker-desktop", "minikube", "rancher-desktop", "k3d-",
                       "colima", "orbstack")
LOCAL_HOSTS = {"localhost", "host.docker.internal", "kubernetes.docker.internal"}
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "ReplicaSet"}
CERT_MANAGER_ANNOTATIONS = ("cert-manager.io/cluster-issuer", "cert-manager.io/issuer")
SECRET_TEMPLATE = "{{.type}}{{range $k, $v := .data}} {{$k}}{{end}}"


# ---------------------------------------------------------------- report


@dataclass
class Report:
    blockers: list[str] = field(default_factory=list)

    def section(self, title: str) -> None:
        print(f"\n{title}")

    def ok(self, msg: str) -> None:
        print(f"  [ ok ] {msg}")

    def warn(self, msg: str) -> None:
        print(f"  [WARN] {msg}")

    def info(self, msg: str) -> None:
        print(f"         {msg}")

    def blocked(self, msg: str) -> None:
        print(f"  [BLOCKED] {msg}")
        self.blockers.append(msg)


# ---------------------------------------------------------------- tools and subprocesses


def find_tool(name: str, env_var: str) -> str | None:
    """Env override, then PATH, then %USERPROFILE%\\bin (where this workstation keeps helm)."""
    override = os.environ.get(env_var)
    if override and Path(override).is_file():
        return override
    found = shutil.which(name)
    if found:
        return found
    home_bin = Path(os.environ.get("USERPROFILE") or Path.home()) / "bin"
    for candidate in (home_bin / f"{name}.exe", home_bin / name):
        if candidate.is_file():
            return str(candidate)
    return None


@dataclass
class Result:
    rc: int | None          # None: the tool could not be started or timed out
    out: str
    err: str


def run(args: list[str], timeout: float = 60) -> Result:
    """Run a command (argument list, never a shell) and capture its output."""
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, cwd=REPO, check=False)
    except OSError:  # not found, or not an executable (e.g. a .ps1 shim on Windows)
        return Result(None, "", "could not be started")
    except subprocess.TimeoutExpired:
        return Result(None, "", "timed out")
    return Result(proc.returncode, proc.stdout, proc.stderr)


def first_error_line(text: str, limit: int = 200) -> str:
    """The first 'Error' line of a tool's stderr, shortened and with credential-looking parts
    removed, so a parse error can never echo a secret from the values file."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    line = next((ln for ln in lines if "error" in ln.lower()), lines[0] if lines else "")
    if scan_text(line):
        return "(error message withheld: it looks like it contains a credential)"
    return line[:limit]


# ---------------------------------------------------------------- 1. cluster identity


def is_local_name(name: str) -> bool:
    return (name or "").lower().startswith(LOCAL_NAME_PREFIXES)


def is_local_ip(text: str) -> bool:
    """Loopback or unspecified address, including IPv4-mapped IPv6 (::ffff:127.0.0.1)."""
    try:
        ip = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified


def is_local_host(host: str) -> bool:
    """A host name or IP that means 'this machine' (no DNS lookup)."""
    host = (host or "").strip().strip("[]").rstrip(".").lower()
    if not host:
        return False
    return host in LOCAL_HOSTS or host.endswith(".localhost") or is_local_ip(host)


def server_host(server: str) -> str:
    return urllib.parse.urlparse(server or "").hostname or ""


def is_local_server(server: str) -> bool:
    return is_local_host(server_host(server))


def resolves_to_local(host: str) -> bool:
    """True if DNS (or the hosts file) maps the host to a loopback/unspecified address,
    e.g. 127.0.0.1.nip.io or 127.1. Unresolvable hosts return False (reported elsewhere)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False
    return any(is_local_ip(str(info[4][0])) for info in infos)


def resolve_context(config: dict, context: str) -> tuple[str, str] | None:
    """(cluster name, server URL) of a context from `kubectl config view -o json`.
    Only the contexts and clusters lists are read; user entries are never touched."""
    ctx = next((c for c in config.get("contexts") or [] if c.get("name") == context), None)
    if ctx is None:
        return None
    cluster_name = (ctx.get("context") or {}).get("cluster", "")
    cluster = next((c for c in config.get("clusters") or [] if c.get("name") == cluster_name), {})
    return cluster_name, (cluster.get("cluster") or {}).get("server", "")


def check_cluster(rep: Report, kubectl: str | None, args) -> bool:
    """Returns True only when the context is verified (safe to query Secrets in)."""
    rep.section("1. Cluster identity")
    if not args.context:
        rep.blocked("no --context given: name the production kube-context explicitly")
    if not args.expect_server:
        rep.blocked("no --expect-server given: pass the API server URL verified out-of-band")
    if not kubectl:
        rep.blocked("kubectl not found (set TG_KUBECTL or put it on PATH)")
        return False
    if not args.context:
        res = run([kubectl, "config", "get-contexts", "-o", "name"], timeout=20)
        names = " ".join(res.out.split()) if res.rc == 0 else "(could not list)"
        rep.info(f"contexts in kubeconfig: {names}")
        return False

    res = run([kubectl, "config", "view", "-o", "json"], timeout=20)
    if res.rc != 0:
        rep.blocked("kubectl config view failed: " + first_error_line(res.err))
        return False
    resolved = resolve_context(json.loads(res.out or "{}"), args.context)
    if resolved is None:
        rep.blocked(f"context {args.context} does not exist in the kubeconfig")
        return False
    cluster, server = resolved
    rep.ok(f"context {args.context} -> cluster {cluster} -> server {server or '(none)'}")

    # Verified only when nothing looks local AND the human-checked --expect-server matches.
    # An unverified cluster is never contacted (no version, UID or Secret lookups).
    verified = bool(args.expect_server)
    if is_local_name(args.context) or is_local_name(cluster):
        rep.blocked(f"{args.context} / {cluster} is a local development cluster, not production")
        verified = False
    if is_local_server(server) or resolves_to_local(server_host(server)):
        rep.blocked(f"server {server} is a local address, not production")
        verified = False
    if args.expect_server and server != args.expect_server:
        rep.blocked(f"server {server or '(none)'} does not equal --expect-server "
                    f"{args.expect_server}")
        verified = False
    elif args.expect_server:
        rep.ok("server equals --expect-server")
    if not verified:
        rep.info("cluster not contacted: its identity is not verified")
        return False
    return check_reachable(rep, kubectl, args)


def check_reachable(rep: Report, kubectl: str, args) -> bool:
    ctx = ["--context", args.context, "--request-timeout=10s"]
    res = run([kubectl, *ctx, "version", "-o", "json"], timeout=30)
    try:
        version = json.loads(res.out or "{}").get("serverVersion", {}).get("gitVersion")
    except json.JSONDecodeError:
        version = None
    if not version:
        rep.blocked(f"cluster of {args.context} is unreachable: " + first_error_line(res.err))
        return False
    rep.ok(f"reachable, server version {version}")
    res = run([kubectl, *ctx, "get", "namespace", "kube-system",
               "-o", "jsonpath={.metadata.uid}"], timeout=30)
    uid = res.out.strip() if res.rc == 0 else ""
    if not uid:
        rep.blocked("could not read the kube-system namespace UID: " + first_error_line(res.err))
        return False
    rep.ok(f"kube-system UID {uid}")
    if args.expect_cluster_uid and uid != args.expect_cluster_uid:
        rep.blocked("kube-system UID does not equal --expect-cluster-uid "
                    f"{args.expect_cluster_uid}")
        return False
    if args.expect_cluster_uid:
        rep.ok("kube-system UID equals --expect-cluster-uid")
    else:
        rep.warn("no --expect-cluster-uid given: the cluster is identified by its server URL only")
    return True


# ---------------------------------------------------------------- 2. private values file

CREDENTIAL_RULES = [
    ("pem-block", re.compile(r"-----BEGIN [A-Z0-9 ]*(PRIVATE KEY|CERTIFICATE)-----")),
    ("url-with-password", re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@", re.I)),
    ("dockerconfigjson", re.compile(r"\.dockerconfigjson")),
    ("aws-access-key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("aws-secret-key", re.compile(r"aws_secret_access_key", re.I)),
    ("password-assignment", re.compile(r"\b(password|passwd|secret|token)\s*=\s*['\"]?[^\s'\";]",
                                       re.I)),
    ("token-prefix", re.compile(r"(?<![A-Za-z0-9])(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|"
                                r"xox[abposr]-[A-Za-z0-9-]{10,}|"
                                r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})")),
]
# Key names that suggest a credential (mapping keys and extraEnv names).
SENSITIVE_NAME = re.compile(r"password|passwd|secret|token|api[_-]?key|private[_-]?key|"
                            r"access[_-]?key|credential", re.I)
# The chart's fields that NAME a Secret or a key inside one; their values are names, not secrets.
REFERENCE_KEYS = {"existingsecret", "secretname", "key", "usernamekey", "passwordkey", "cakey",
                  "certkey", "keykey"}
SECRET_OBJECT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}")
EMPTY_VALUES = {"", "null", "~"}
LINE_KEY = re.compile(r"^\s*-?\s*['\"]?([A-Za-z0-9_.-]+)['\"]?\s*:\s*(.*)$")


def is_sensitive_name(name: str) -> bool:
    """A key or env name that suggests a credential; *_FILE/*_PATH only point at one."""
    low = name.lower()
    if low.endswith(("_file", "_path", "file", "path")):
        return False
    return bool(SENSITIVE_NAME.search(name))


def is_secret_literal(key: str, value) -> bool:
    """True when `key: value` looks like a credential written into the values file."""
    if not is_sensitive_name(key) or isinstance(value, (dict, list)):
        return False
    text = "" if value is None else str(value).strip()
    if text in EMPTY_VALUES:
        return False
    if key.lower() in REFERENCE_KEYS:
        return not SECRET_OBJECT_NAME.fullmatch(text)
    return True


def _structural_hits(text: str) -> list[tuple[int, str]] | None:
    """Walk the YAML node tree (any style: block, inline maps, extraEnv lists).
    Returns None when the text is not valid YAML."""
    try:
        roots = list(yaml.compose_all(text))
    except yaml.YAMLError:
        return None
    hits = []

    def scalar(node):
        return node.value if isinstance(node, yaml.ScalarNode) else None

    def walk(node):
        if isinstance(node, yaml.MappingNode):
            pairs = {scalar(k): v for k, v in node.value if scalar(k) is not None}
            env_name, env_value = scalar(pairs.get("name")), pairs.get("value")
            if env_name and isinstance(env_value, yaml.ScalarNode) \
                    and is_sensitive_name(env_name) and env_value.value.strip() not in EMPTY_VALUES:
                hits.append((env_value.start_mark.line + 1, "sensitive-env-with-literal-value"))
            for key, value in pairs.items():
                if isinstance(value, yaml.ScalarNode) and is_secret_literal(key, value.value):
                    hits.append((value.start_mark.line + 1, "secret-like-key-with-literal-value"))
            for _, value in node.value:
                walk(value)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                walk(item)

    for root in roots:
        if root is not None:
            walk(root)
    return hits


def _line_key_hits(lines: list[str]) -> list[tuple[int, str]]:
    """Fallback for invalid YAML: `key: value` lines only."""
    hits = []
    for number, line in enumerate(lines, start=1):
        match = LINE_KEY.match(line)
        if match and not line.lstrip().startswith("#"):
            value = match.group(2).split(" #")[0].strip().strip("'\"")
            if is_secret_literal(match.group(1), value):
                hits.append((number, "secret-like-key-with-literal-value"))
    return hits


def scan_text(text: str) -> list[tuple[int, str]]:
    """Credential-looking content as sorted (line number, rule) pairs.
    The matched content is never returned."""
    lines = text.splitlines()
    hits = set()
    for number, line in enumerate(lines, start=1):
        if line.lstrip().startswith("#"):
            continue
        for rule, pattern in CREDENTIAL_RULES:
            if pattern.search(line):
                hits.add((number, rule))
    structural = _structural_hits(text)
    hits.update(structural if structural is not None else _line_key_hits(lines))
    return sorted(hits)


def check_git_status(rep: Report, values: Path) -> None:
    """Ask the Git work tree that CONTAINS the file (this repo or any other, e.g. an ops repo)
    whether it is ignored and untracked."""
    git = ["git", "-C", str(values.parent)]
    inside = run([*git, "rev-parse", "--is-inside-work-tree"], timeout=20)
    if inside.rc is None:
        rep.blocked("git not found: cannot check that the values file is ignored and untracked")
        return
    if inside.rc != 0 or inside.out.strip() != "true":
        rep.ok("outside any Git work tree (it cannot be committed by accident)")
        return
    ignored = run([*git, "check-ignore", "-q", str(values)], timeout=20).rc == 0
    tracked = run([*git, "ls-files", "--error-unmatch", str(values)], timeout=20).rc == 0
    if ignored:
        rep.ok("ignored by Git")
    else:
        rep.blocked("NOT ignored by Git")
    if tracked:
        rep.blocked("tracked by Git: remove it from the index")
    else:
        rep.ok("not tracked by Git")


def placeholder_paths(data: object, path: str = "") -> list[str]:
    """Key paths whose VALUE still holds the placeholder. Comments are not values, so a comment
    that explains the placeholder does not keep the gate blocked."""
    if isinstance(data, dict):
        return [p for k, v in data.items()
                for p in placeholder_paths(v, f"{path}.{k}" if path else str(k))]
    if isinstance(data, list):
        return [p for i, v in enumerate(data) for p in placeholder_paths(v, f"{path}[{i}]")]
    return [path or "(document)"] if PLACEHOLDER in str(data) else []


def check_values_file(rep: Report, values: Path) -> bool:
    rep.section(f"2. Private values file ({values})")
    if not values.is_file():
        rep.blocked("values file is missing (copy values-prod.example.yaml and fill it in)")
        return False
    check_git_status(rep, values.resolve())
    text = values.read_text(encoding="utf-8", errors="replace")
    try:
        paths = placeholder_paths(yaml.safe_load(text))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark else ""
        rep.blocked(f"values file is not valid YAML{where}")
        paths = [f"line {n}" for n, ln in enumerate(text.splitlines(), 1)
                 if PLACEHOLDER in ln.split("#", 1)[0]]
    if paths:
        rep.blocked(f"{len(paths)} value(s) still hold the production placeholder {PLACEHOLDER}: "
                    + ", ".join(paths))
    else:
        rep.ok(f"no {PLACEHOLDER} placeholders")
    hits = scan_text(text)
    for number, rule in hits:
        rep.blocked(f"line {number}: credential-looking content ({rule}); move it into a Secret")
    if not hits:
        rep.ok("no credential-looking content")
    return True


# ---------------------------------------------------------------- 3. rendered chart


def helm_template(helm: str, args, extra: list[str] | None = None) -> Result:
    cmd = [helm, "template", args.release, str(CHART), "-f", str(args.values),
           "--namespace", args.namespace, *(extra or [])]
    return run(cmd, timeout=120)


def pod_specs(doc: dict) -> list[dict]:
    """Pod specs of a workload document (CronJobs one level deeper)."""
    kind, spec = doc.get("kind"), doc.get("spec") or {}
    if kind in WORKLOAD_KINDS:
        return [(spec.get("template") or {}).get("spec") or {}]
    if kind == "CronJob":
        job = (spec.get("jobTemplate") or {}).get("spec") or {}
        return [(job.get("template") or {}).get("spec") or {}]
    if kind == "Pod":
        return [spec]
    return []


def containers(pod: dict) -> list[dict]:
    return list(pod.get("initContainers") or []) + list(pod.get("containers") or [])


NOT_LITERAL = "(set from a reference)"


def effective_env(container: dict) -> dict[str, str]:
    """name -> value as Kubernetes applies it: for a duplicated name the LAST entry wins
    (the chart appends extraEnv after its own settings)."""
    env = {}
    for entry in container.get("env") or []:
        if entry.get("name"):
            env[entry["name"]] = str(entry["value"]) if "value" in entry else NOT_LITERAL
    return env


def duplicate_env_names(docs: list[dict]) -> list[tuple[str, str]]:
    """(container, env name) pairs where a name is set more than once (an override)."""
    found = []
    for doc in docs:
        where = f"{doc.get('kind')}/{(doc.get('metadata') or {}).get('name')}"
        for pod in pod_specs(doc):
            for c in containers(pod):
                names = [e.get("name") for e in c.get("env") or [] if e.get("name")]
                for name in sorted({n for n in names if names.count(n) > 1}):
                    found.append((f"{where}/{c.get('name')}", name))
    return found


def env_values(docs: list[dict], name: str) -> list[str]:
    """The effective value of an env var in every container that sets it."""
    return [env[name] for d in docs for p in pod_specs(d) for c in containers(p)
            for env in [effective_env(c)] if name in env]


def single_env_value(docs: list[dict], name: str) -> str:
    """The one effective value shared by every container ("" if unset). Containers that
    disagree yield a marker that fails every settings check."""
    values = set(env_values(docs, name))
    if len(values) > 1:
        return f"(containers disagree on {name})"
    return values.pop() if values else ""


def check_render(rep: Report, helm: str | None, args) -> list[dict] | None:
    rep.section("3. Rendered chart")
    if not helm:
        rep.blocked("helm not found (set TG_HELM, put it on PATH or in %USERPROFILE%\\bin)")
        return None
    if not args.values.is_file():
        rep.blocked("cannot render: the values file is missing")
        return None
    res = helm_template(helm, args)
    if res.rc != 0:
        rep.blocked("helm template fails: " + first_error_line(res.err))
        docs = None
    else:
        docs = [d for d in yaml.safe_load_all(res.out) if isinstance(d, dict)]
        rep.ok(f"helm template passes ({len(docs)} objects)")

    guard = helm_template(helm, args, ["--set", "agent.rbac.allowActions=true"])
    if guard.rc != 0 and ALLOW_ACTIONS_MESSAGE in guard.err:
        rep.ok(f"negative guard: allowActions=true is refused ({ALLOW_ACTIONS_MESSAGE})")
    else:
        rep.blocked("negative guard: rendering with agent.rbac.allowActions=true did not fail "
                    f"with \"{ALLOW_ACTIONS_MESSAGE}\"")
    if docs is None:
        return None

    envs = set(env_values(docs, "TG_ENV"))
    if envs == {"prod"}:
        rep.ok("effective environment is prod (TG_ENV)")
    else:
        rep.blocked(f"effective environment is {sorted(envs) or 'unset'}, not prod")
    duplicates = duplicate_env_names(docs)
    for where, name in duplicates:
        rep.blocked(f"{where}: env {name} is set twice (extraEnv overrides a chart setting)")
    if not duplicates:
        rep.ok("no env var is set twice in a container (no extraEnv overrides)")
    action_rbac = [d["metadata"]["name"] for d in docs
                   if d.get("kind") in ("Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding")
                   and str((d.get("metadata") or {}).get("name", "")).endswith("-agent-actions")]
    if action_rbac:
        rep.blocked(f"agent action RBAC would be created: {', '.join(action_rbac)}")
    else:
        rep.ok("no *-agent-actions Role/RoleBinding in the render")
    return docs


# ---------------------------------------------------------------- 4. images


def is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def registry_host(ref: str) -> str:
    """Host of an image's registry without port or IPv6 brackets ("" if there is no registry
    segment): '[::1]:5000/x:1' -> '::1', 'r.example.com:5000/x:1' -> 'r.example.com'."""
    segments = ref.partition("@")[0].split("/")
    if len(segments) < 2:
        return ""
    first = segments[0]
    if first.startswith("["):
        return first[1:].partition("]")[0]
    return first.rsplit(":", 1)[0] if ":" in first else first


def image_problems(ref: str) -> list[str]:
    """Why an image reference is not acceptable for prod (empty list = fine)."""
    problems = []
    if not ref:
        return ["empty image reference"]
    if PLACEHOLDER in ref:
        problems.append(f"contains {PLACEHOLDER}")
    if ".invalid" in ref:
        problems.append("uses a .invalid example host")
    name, _, digest = ref.partition("@")
    segments = name.split("/")
    first = segments[0]
    has_registry = len(segments) > 1 and ("." in first or ":" in first or first == "localhost")
    host = registry_host(ref)
    if not has_registry:
        problems.append("no explicit registry host (implicit Docker Hub)")
    elif is_local_host(host):
        problems.append("localhost registry")
    elif "." not in host and not is_ip(host):
        problems.append(f"single-label registry host {host} (a local/kind-only registry)")
    last = segments[-1]
    tag = last.split(":", 1)[1] if ":" in last else ""
    if digest:
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            problems.append("digest is not sha256:<64 hex>")
    elif tag.lower() in ("", "latest", "local"):
        problems.append(f"tag {tag or '(empty)'} is not a pinned version and there is no digest")
    return problems


def rendered_images(docs: list[dict]) -> list[tuple[str, str, str]]:
    """(object kind/name, image, pull policy) of every container and init container."""
    found = []
    for doc in docs:
        where = f"{doc.get('kind')}/{(doc.get('metadata') or {}).get('name')}"
        for pod in pod_specs(doc):
            for c in containers(pod):
                image, policy = c.get("image") or "", c.get("imagePullPolicy") or ""
                found.append((where, str(image), str(policy)))
    return found


def registry_lookup(docker: str, ref: str) -> bool:
    """Read-only manifest lookup; registry output is discarded."""
    if run([docker, "buildx", "imagetools", "inspect", ref], timeout=60).rc == 0:
        return True
    return run([docker, "manifest", "inspect", ref], timeout=60).rc == 0


def check_images(rep: Report, docs: list[dict] | None, args) -> None:
    rep.section("4. Images")
    if docs is None:
        rep.blocked("skipped: no successful render")
        return
    images = rendered_images(docs)
    unique = sorted({img for _, img, _ in images})
    for where, img, policy in images:
        if policy == "Never":
            rep.blocked(f"{where}: imagePullPolicy Never for {img}")
    clean = []
    for img in unique:
        problems = image_problems(img)
        if problems:
            rep.blocked(f"{img}: {'; '.join(problems)}")
        else:
            rep.ok(f"{img}: explicit registry and pinned reference")
            clean.append(img)
    if args.skip_network:
        rep.blocked("--skip-network: registry existence of the images was not checked")
        return
    docker = find_tool("docker", "TG_DOCKER")
    if not docker:
        rep.blocked("docker not found: cannot check that the images exist in the registry")
        return
    for img in clean:
        if resolves_to_local(registry_host(img)):
            rep.blocked(f"{img}: the registry host resolves to a local address")
        elif registry_lookup(docker, img):
            rep.ok(f"{img}: found in the registry")
        else:
            rep.blocked(f"{img}: registry lookup failed (missing image, no access or no login)")


# ---------------------------------------------------------------- 5. required Secrets


@dataclass
class SecretNeed:
    keys: set[str] = field(default_factory=set)
    any_keys: bool = False            # a whole Secret is mounted or imported (no item list)
    type: str = ""                    # expected type; "" = any
    optional: bool = True             # stays True only if every reference is optional
    cert_manager: bool = False
    used_by: set[str] = field(default_factory=set)


def _need(needs: dict[str, SecretNeed], name: str, where: str, optional: bool) -> SecretNeed:
    need = needs.setdefault(name, SecretNeed())
    need.optional = need.optional and optional
    need.used_by.add(where)
    return need


def _add_secret_volume(needs, where, secret: dict) -> None:
    name = secret.get("secretName") or secret.get("name")
    if not name:
        return
    need = _need(needs, name, where, bool(secret.get("optional")))
    items = secret.get("items") or []
    need.keys.update(i["key"] for i in items if i.get("key"))
    need.any_keys = need.any_keys or not items


def required_secrets(docs: list[dict]) -> dict[str, SecretNeed]:
    """Every Secret the rendered objects reference, with the keys and type they need."""
    needs: dict[str, SecretNeed] = {}
    for doc in docs:
        where = f"{doc.get('kind')}/{(doc.get('metadata') or {}).get('name')}"
        for pod in pod_specs(doc):
            for c in containers(pod):
                for env in c.get("env") or []:
                    ref = (env.get("valueFrom") or {}).get("secretKeyRef")
                    if ref and ref.get("name"):
                        need = _need(needs, ref["name"], where, bool(ref.get("optional")))
                        need.keys.add(ref["key"])
                for source in c.get("envFrom") or []:
                    ref = source.get("secretRef")
                    if ref and ref.get("name"):
                        _need(needs, ref["name"], where, bool(ref.get("optional"))).any_keys = True
            for vol in pod.get("volumes") or []:
                if vol.get("secret"):
                    _add_secret_volume(needs, where, vol["secret"])
                for source in (vol.get("projected") or {}).get("sources") or []:
                    if source.get("secret"):
                        _add_secret_volume(needs, where, source["secret"])
            for pull in pod.get("imagePullSecrets") or []:
                if pull.get("name"):
                    need = _need(needs, pull["name"], where, False)
                    need.type, need.keys = "kubernetes.io/dockerconfigjson", {".dockerconfigjson"}
        if doc.get("kind") == "Ingress":
            annotations = (doc.get("metadata") or {}).get("annotations") or {}
            managed = any(a in annotations for a in CERT_MANAGER_ANNOTATIONS)
            for tls in (doc.get("spec") or {}).get("tls") or []:
                if tls.get("secretName"):
                    need = _need(needs, tls["secretName"], where, False)
                    need.type, need.cert_manager = "kubernetes.io/tls", managed
                    need.keys.update({"tls.crt", "tls.key"})
    return needs


def parse_secret_listing(text: str) -> tuple[str, set[str]]:
    """Output of SECRET_TEMPLATE ("<type> key1 key2") -> (type, key names)."""
    parts = text.split()
    return (parts[0], set(parts[1:])) if parts else ("", set())


def describe_need(need: SecretNeed) -> str:
    keys = ", ".join(sorted(need.keys)) or "-"
    if need.any_keys:
        keys += " (+ whole Secret mounted)"
    flags = " [optional]" if need.optional else ""
    return f"keys: {keys} | type: {need.type or 'any'}{flags}"


def check_secrets(rep: Report, docs: list[dict] | None, kubectl: str | None, verified: bool,
                  args) -> None:
    rep.section(f"5. Required Secrets in {args.namespace} (names, types and key names only)")
    if docs is None:
        rep.blocked("skipped: no successful render to derive the required Secrets from")
        return
    needs = required_secrets(docs)
    if not needs:
        rep.warn("the render references no Secrets")
    for name, need in sorted(needs.items()):
        rep.info(f"{name} -> {describe_need(need)}")
    if not verified or not kubectl:
        rep.blocked("Secrets not checked in the cluster: no verified production context")
        return
    for name, need in sorted(needs.items()):
        check_one_secret(rep, kubectl, args, name, need)


def check_one_secret(rep: Report, kubectl: str, args, name: str, need: SecretNeed) -> None:
    if need.cert_manager:
        rep.ok(f"{name}: provided by cert-manager (Ingress annotation)")
        return
    res = run([kubectl, "--context", args.context, "--request-timeout=10s", "get", "secret", name,
               "-n", args.namespace, "-o", f"go-template={SECRET_TEMPLATE}"], timeout=30)
    if res.rc != 0:
        reason = ("missing" if "NotFound" in res.err
                  else "access denied" if "Forbidden" in res.err else "lookup failed")
        if need.optional:
            rep.warn(f"secret {name} (optional): {reason}")
        else:
            rep.blocked(f"secret {name}: {reason}")
        return
    kind, keys = parse_secret_listing(res.out)
    problems = []
    if need.type and kind != need.type:
        problems.append(f"type {kind}, expected {need.type}")
    missing = sorted(need.keys - keys)
    if missing:
        problems.append(f"missing keys {', '.join(missing)}")
    if problems:
        rep.blocked(f"secret {name}: {'; '.join(problems)}")
    else:
        rep.ok(f"secret {name}: present ({kind}, keys {', '.join(sorted(keys)) or '-'})")


# ---------------------------------------------------------------- 6. effective settings


def deep_merge(base: dict, over: dict) -> dict:
    merged = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def get(d: dict, *path, default=None):
    for part in path:
        if not isinstance(d, dict):
            return default
        d = d.get(part)
    return default if d is None else d


def merged_values(values: Path) -> dict:
    base = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8")) or {}
    over = {}
    if values.is_file():
        try:
            over = yaml.safe_load(values.read_text(encoding="utf-8", errors="replace")) or {}
        except yaml.YAMLError:
            over = {}  # reported as a blocker in section 2
    return deep_merge(base, over if isinstance(over, dict) else {})


SETTINGS_ENV = ("TG_AUTH_MODE", "TG_OIDC_ISSUER", "TG_OIDC_AUDIENCE",
                "TG_KAFKA_SECURITY_PROTOCOL", "TG_KAFKA_ALLOW_PLAINTEXT", "TG_KAFKA_BOOTSTRAP",
                "TG_CORS_ORIGINS")


def settings_from_render(docs: list[dict], values: dict) -> dict:
    """Settings as the pods would see them (effective env, last entry wins)."""
    def env(name: str) -> str:
        return single_env_value(docs, name)

    ingress = next((d for d in docs if d.get("kind") == "Ingress"), None)
    rules = get(ingress or {}, "spec", "rules", default=[])
    tls = get(ingress or {}, "spec", "tls", default=[])
    return {
        "source": "rendered chart",
        "auth_mode": env("TG_AUTH_MODE"),
        "issuer": env("TG_OIDC_ISSUER"),
        "audience": env("TG_OIDC_AUDIENCE"),
        "kafka_protocol": env("TG_KAFKA_SECURITY_PROTOCOL"),
        "kafka_allow_plaintext": env("TG_KAFKA_ALLOW_PLAINTEXT").lower() != "false",
        "kafka_bootstrap": env("TG_KAFKA_BOOTSTRAP"),
        "cors": env("TG_CORS_ORIGINS"),
        "ingress_enabled": ingress is not None,
        "ingress_host": (rules[0].get("host") if rules else "") or "",
        "ingress_tls": bool(tls),
        "allow_actions": bool(get(values, "agent", "rbac", "allowActions")),
        "conflicts": [name for name in SETTINGS_ENV
                      if len(set(env_values(docs, name))) > 1],
    }


def settings_from_values(values: dict) -> dict:
    return {
        "source": "values (the render failed)",
        "auth_mode": get(values, "auth", "mode", default=""),
        "issuer": get(values, "auth", "oidc", "issuer", default=""),
        "audience": get(values, "auth", "oidc", "audience", default=""),
        "kafka_protocol": get(values, "kafka", "securityProtocol", default=""),
        "kafka_allow_plaintext": bool(get(values, "kafka", "allowPlaintext")),
        "kafka_bootstrap": get(values, "kafka", "bootstrap", default=""),
        "cors": get(values, "corsOrigins", default=""),
        "ingress_enabled": bool(get(values, "ingress", "enabled")),
        "ingress_host": get(values, "ingress", "host", default=""),
        "ingress_tls": bool(get(values, "ingress", "tls", "enabled")),
        "allow_actions": bool(get(values, "agent", "rbac", "allowActions")),
    }


def settings_problems(s: dict) -> list[str]:
    problems = [f"containers disagree on the effective value of {name}"
                for name in s.get("conflicts", [])]
    if s["auth_mode"] != "oidc":
        problems.append(f"auth mode is {s['auth_mode'] or 'unset'}, not oidc")
    if not str(s["issuer"]).startswith("https://"):
        problems.append("OIDC issuer is not an https:// URL")
    if not s["audience"]:
        problems.append("OIDC audience is empty")
    if s["kafka_protocol"] not in ("SSL", "SASL_SSL"):
        problems.append(f"Kafka securityProtocol is {s['kafka_protocol'] or 'unset'}, "
                        "not SSL or SASL_SSL")
    if s["kafka_allow_plaintext"]:
        problems.append("kafka.allowPlaintext is not false")
    if not (s["ingress_enabled"] and s["ingress_tls"] and s["ingress_host"]):
        problems.append("ingress is not enabled with TLS and a host")
    origins = [o.strip() for o in str(s["cors"]).split(",") if o.strip()]
    if not origins or any(not o.startswith("https://") for o in origins):
        problems.append("corsOrigins must list https:// origins only")
    elif s["ingress_host"] and f"https://{s['ingress_host']}" not in origins:
        problems.append(f"corsOrigins does not include https://{s['ingress_host']}")
    if s["allow_actions"]:
        problems.append("agent.rbac.allowActions is true")
    return problems


def split_host_port(item: str) -> tuple[str, int] | None:
    match = re.fullmatch(r"\[?([^\]]+?)\]?:(\d+)", item.strip())
    return (match.group(1), int(match.group(2))) if match else None


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise urllib.error.URLError("redirect to a non-https URL refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def oidc_discovery_issuer(issuer: str) -> str:
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    opener = urllib.request.build_opener(_HttpsOnlyRedirect)
    with opener.open(urllib.request.Request(url, headers={"Accept": "application/json"}),
                     timeout=5) as resp:
        return str(json.loads(resp.read(1_000_000)).get("issuer", ""))


def check_settings(rep: Report, docs: list[dict] | None, args) -> None:
    rep.section("6. Effective production settings")
    values = merged_values(args.values)
    s = settings_from_render(docs, values) if docs is not None else settings_from_values(values)
    rep.info(f"read from: {s['source']}")
    problems = settings_problems(s)
    for problem in problems:
        rep.blocked(problem)
    if not problems:
        rep.ok("OIDC auth over https, encrypted Kafka, HTTPS ingress, https CORS, "
               "agent actions disabled")
    if args.skip_network:
        rep.blocked("--skip-network: DNS and OIDC discovery were not checked "
                    "(a full gate run needs network checks)")
        return
    check_network(rep, s)


def check_network(rep: Report, s: dict) -> None:
    host = s["ingress_host"]
    if not host:
        rep.blocked("no ingress host to resolve")
    else:
        try:
            socket.getaddrinfo(host, 443)
            rep.ok(f"ingress host {host} resolves")
        except OSError:
            rep.blocked(f"ingress host {host} does not resolve in DNS")
    issuer = str(s["issuer"])
    if issuer.startswith("https://"):
        try:
            found = oidc_discovery_issuer(issuer)
            if found == issuer:
                rep.ok("OIDC discovery document matches the configured issuer")
            else:
                rep.blocked(f"OIDC discovery returns issuer {found or '(none)'}, "
                            f"expected {issuer}")
        except (OSError, ValueError) as exc:
            rep.blocked(f"OIDC discovery for {issuer} failed ({type(exc).__name__})")
    for item in str(s["kafka_bootstrap"]).split(","):
        target = split_host_port(item)
        if not target:
            rep.warn(f"Kafka bootstrap entry {item.strip() or '(empty)'} is not host:port")
            continue
        try:
            socket.create_connection(target, timeout=5).close()
            rep.ok(f"Kafka bootstrap {target[0]}:{target[1]} accepts TCP connections")
        except OSError:
            rep.warn(f"Kafka bootstrap {target[0]}:{target[1]} not reachable from this "
                     "workstation (it may not share the cluster's network)")


# ---------------------------------------------------------------- 7. Kafka topics


def check_topics(rep: Report, args) -> None:
    rep.section("7. Kafka topics (not verifiable read-only without credentials)")
    topics = get(merged_values(args.values), "kafka", "topics", default={})
    spans = topics.get("spans", "otlp_spans")
    others = [topics.get(k, d) for k, d in (("risk", "traceguard.risk"),
                                            ("alerts", "traceguard.alerts"),
                                            ("dlq", "traceguard.dlq"))]
    rep.warn(f"confirm topic {spans} exists with exactly ONE partition")
    rep.warn(f"confirm topics {', '.join(others)} exist")
    rep.warn("confirm max.message.bytes >= 10485760 on the spans topic (and the broker allows it)")


# ---------------------------------------------------------------- main


def parse_args(argv: list[str] | None):
    parser = argparse.ArgumentParser(description="READ-ONLY TraceGuard production readiness gate")
    parser.add_argument("--context", default="", help="production kube-context name")
    parser.add_argument("--expect-server", default="",
                        help="API server URL of that context, verified out-of-band")
    parser.add_argument("--expect-cluster-uid", default="", help="expected kube-system UID")
    parser.add_argument("--namespace", default="traceguard-prod")
    parser.add_argument("--values", default=str(DEFAULT_VALUES), type=Path)
    parser.add_argument("--release", default="traceguard")
    parser.add_argument("--skip-network", action="store_true",
                        help="skip registry, DNS, OIDC discovery and Kafka TCP checks")
    args = parser.parse_args(argv)
    args.values = args.values if args.values.is_absolute() else Path.cwd() / args.values
    return args


def summarize(rep: Report) -> int:
    print("\nSummary")
    if rep.blockers:
        print(f"  PRODUCTION DEPLOYMENT: BLOCKED ({len(rep.blockers)} blocker(s))")
        for blocker in rep.blockers:
            print(f"   - {blocker}")
    else:
        print("  PREFLIGHT PASSED: all gate checks passed. An explicit human authorization is "
              "still required before any push or deploy.")
    print(f"  {CLOSING}")
    return 1 if rep.blockers else 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rep = Report()
    print("TraceGuard production readiness (read-only: changes nothing, prints no secret values)")
    try:
        kubectl = find_tool("kubectl", "TG_KUBECTL")
        helm = find_tool("helm", "TG_HELM")
        verified = check_cluster(rep, kubectl, args)
        check_values_file(rep, args.values)
        docs = check_render(rep, helm, args)
        check_images(rep, docs, args)
        check_secrets(rep, docs, kubectl, verified, args)
        check_settings(rep, docs, args)
        check_topics(rep, args)
    except Exception as exc:  # the checker itself failed: never report that as a pass
        print(f"\n[ERROR] the readiness checker failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    return summarize(rep)


if __name__ == "__main__":
    sys.exit(main())
