"""Record real backend responses once, replay them in tests (no cluster, no network).

RecordingBackend wraps LiveBackend and stores every get_json / kubectl answer under a stable
key; ReplayBackend answers from that file and raises KeyError for anything not recorded, so a
test can never silently hit a real service.
"""

from __future__ import annotations

import json
from pathlib import Path


def _key(kind: str, *parts) -> str:
    return json.dumps([kind, *parts], sort_keys=True, default=str)


class RecordingBackend:
    def __init__(self, inner):
        self.inner = inner
        self.records: dict[str, object] = {}
        self.t0 = inner.now()

    def get_json(self, base, path, params=None, timeout=5.0):
        p = {k: v for k, v in (params or {}).items() if k not in ("start", "end")}
        out = self.inner.get_json(base, path, params, timeout)
        self.records[_key("http", base, path, p)] = out
        return out

    def kubectl(self, args, timeout=15.0):
        out = self.inner.kubectl(args, timeout)
        self.records[_key("kubectl", args)] = out
        return out

    def kubectl_write(self, args, namespace=None, timeout=None):
        return self.inner.kubectl_write(args, namespace=namespace, timeout=timeout)

    def now(self):
        return self.t0

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"now": self.t0, "records": self.records}, indent=1),
                        encoding="utf-8")


class ReplayBackend:
    def __init__(self, path: Path):
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        self.t0, self.records = d["now"], d["records"]
        self.kubectl_calls: list[list[str]] = []

    def get_json(self, base, path, params=None, timeout=5.0):
        p = {k: v for k, v in (params or {}).items() if k not in ("start", "end")}
        return self.records[_key("http", base, path, p)]

    def kubectl(self, args, timeout=15.0):
        self.kubectl_calls.append(list(args))
        return self.records[_key("kubectl", args)]

    def kubectl_write(self, args, namespace=None, timeout=None):
        """Approved actions in tests: same path as kubectl (subclasses fake the write)."""
        return self.kubectl(args)

    def now(self):
        return self.t0


def _slim_trace(t: dict) -> dict:
    """Keep what query_traces reads: ids, span names/durations/process, error tags."""
    return {"traceID": t["traceID"],
            "processes": {k: {"serviceName": v.get("serviceName")}
                          for k, v in t.get("processes", {}).items()},
            "spans": [{"operationName": sp["operationName"], "duration": sp["duration"],
                       "processID": sp.get("processID"),
                       "tags": [g for g in sp.get("tags", []) if g.get("key") == "error"]}
                      for sp in t["spans"]]}


def _slim_k8s(it: dict) -> dict:
    """Keep what the k8s tools read: names, times, revision, images, replica/pod status."""
    md = it.get("metadata", {})
    rev = md.get("annotations", {}).get("deployment.kubernetes.io/revision")
    out = {"kind": it.get("kind"),
           "metadata": {"name": md.get("name"), "creationTimestamp": md.get("creationTimestamp"),
                        "annotations": {"deployment.kubernetes.io/revision": rev} if rev else {},
                        "managedFields": [{"time": f["time"]} for f in md.get("managedFields", [])
                                          if f.get("time")]},
           "status": it.get("status", {})}
    spec = it.get("spec", {})
    images = [{"name": c.get("name"), "image": c.get("image")}
              for c in spec.get("template", {}).get("spec", {}).get("containers", [])
              or spec.get("containers", [])]
    if "template" in spec:
        out["spec"] = {"replicas": spec.get("replicas"),
                       "template": {"spec": {"containers": images}}}
    elif "containers" in spec:
        out["spec"] = {"containers": images}
    return out


def sanitize(src: Path, dst: Path, keep_log_lines: int = 120) -> None:
    """Shrink a recording into a test fixture, keeping only what the tools read.

    Jaeger traces and kubectl JSON are cut down to the fields the tools use (so container env,
    volumes, last-applied manifests and ConfigMap contents are dropped); logs keep their last
    `keep_log_lines` lines."""
    d = json.loads(Path(src).read_text(encoding="utf-8"))
    for k, v in d["records"].items():
        kind = json.loads(k)
        if kind[0] == "http" and kind[1] == "jaeger" and isinstance(v, dict):
            v["data"] = [_slim_trace(t) for t in v.get("data", [])]
        elif kind[0] == "kubectl" and isinstance(v, str):
            if "json" in kind[1]:  # `kubectl get ... -o json`; anything else is log text
                obj = json.loads(v)
                obj = ({"items": [_slim_k8s(it) for it in obj["items"]]} if "items" in obj
                       else _slim_k8s(obj))
                d["records"][k] = json.dumps(obj)
            else:
                d["records"][k] = "\n".join(v.splitlines()[-keep_log_lines:])
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    Path(dst).write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")


if __name__ == "__main__":
    import sys

    sanitize(Path(sys.argv[1]), Path(sys.argv[2]))
