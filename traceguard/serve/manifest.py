"""Model bundle manifest: a small JSON file next to the bundle that says what the bundle is.

A manifest records the bundle's SHA-256 checksum and the settings the serving code must agree
with (services, features, lookback, horizon, window size, threshold). The service checks the
checksum *before* it unpickles the bundle, so a swapped or corrupted file is refused before any
of its bytes are interpreted.

Usage (writes <bundle>.json, e.g. deploy/model/bundle.json for deploy/model/bundle.pt):
  python -m traceguard.serve.manifest deploy/model/bundle.pt [--version X] [--source-run Y]
                                      [--created-at 2026-12-19T00:00:00Z] [--out path]
The output is reproducible: created_at is written only when --created-at is given.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

MANIFEST_SCHEMA_VERSION = 1
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ManifestError(ValueError):
    """The manifest file is missing, unreadable or malformed."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def default_manifest_path(bundle_path: Path) -> Path:
    """bundle.pt -> bundle.json (same folder)."""
    return Path(bundle_path).with_suffix(".json")


def build_manifest(bundle: dict, sha256: str, version: str | None = None,
                   source_run: str | None = None, created_at: str | None = None) -> dict:
    """The manifest dict for an already-loaded bundle and its file checksum."""
    out = {"schema_version": MANIFEST_SCHEMA_VERSION,
           "name": str(bundle["name"]),
           "version": version or sha256[:12],
           "sha256": sha256}
    if created_at:
        out["created_at"] = created_at
    out.update({"source_run": source_run,
                "lookback": int(bundle["lookback"]),
                "horizon": int(bundle["horizon"]),
                "window_s": int(bundle["window_s"]),
                "threshold": float(bundle["threshold"]),
                "services": list(bundle["services"]),
                "features": list(bundle["features"])})
    return out


def write_manifest(manifest: dict, path: Path) -> None:
    Path(path).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def check_manifest(m: object) -> dict:
    """Validate the manifest's own structure; ManifestError names the first problem."""
    if not isinstance(m, dict):
        raise ManifestError("manifest must be a JSON object")
    if m.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise ManifestError(f"manifest schema_version must be {MANIFEST_SCHEMA_VERSION}, "
                            f"got {m.get('schema_version')!r}")
    for key in ("name", "version"):
        if not isinstance(m.get(key), str) or not m[key]:
            raise ManifestError(f"manifest field {key!r} must be a non-empty string")
    if not isinstance(m.get("sha256"), str) or not _SHA256.match(m["sha256"]):
        raise ManifestError("manifest field 'sha256' must be 64 lowercase hex characters")
    for key in ("lookback", "horizon", "window_s"):
        if not _is_int(m.get(key)) or m[key] <= 0:
            raise ManifestError(f"manifest field {key!r} must be a positive integer")
    t = m.get("threshold")
    if not isinstance(t, (int, float)) or isinstance(t, bool) or not math.isfinite(t):
        raise ManifestError("manifest field 'threshold' must be a finite number")
    for key in ("services", "features"):
        v = m.get(key)
        if not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v):
            raise ManifestError(f"manifest field {key!r} must be a non-empty list of strings")
    return m


def read_manifest(path: Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise ManifestError(f"manifest {path} not found")
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ManifestError(f"manifest {path} cannot be read: {type(e).__name__}") from None
    return check_manifest(m)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Write the manifest JSON for a model bundle.")
    ap.add_argument("bundle", type=Path)
    ap.add_argument("--version", default=None, help="default: first 12 hex chars of sha256")
    ap.add_argument("--source-run", default=None, help="training run the bundle came from")
    ap.add_argument("--created-at", default=None, help="ISO-8601 time; omitted when not given")
    ap.add_argument("--out", type=Path, default=None, help="default: <bundle>.json")
    a = ap.parse_args(argv)

    from traceguard.serve.bundle import load_bundle_file, validate_bundle

    sha = sha256_file(a.bundle)
    bundle = load_bundle_file(a.bundle)
    validate_bundle(bundle)
    manifest = build_manifest(bundle, sha, a.version, a.source_run, a.created_at)
    out = a.out or default_manifest_path(a.bundle)
    write_manifest(manifest, out)
    print(f"wrote {out} (sha256 {sha[:12]}..., version {manifest['version']})")


if __name__ == "__main__":
    main()
