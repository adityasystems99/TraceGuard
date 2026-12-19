"""Load and validate the model bundle safely.

Order of checks (any failure raises ModelValidationError with a clear message):
  1. manifest: read <bundle>.json (TG_BUNDLE_MANIFEST) and compare the bundle file's SHA-256
     with it, before the bundle is unpickled;
  2. safe unpickling: torch.load(weights_only=True) with an explicit allowlist of the three
     numpy objects a bundle contains (arrays and their dtypes). weights_only=True refuses any
     other Python object, so a bundle cannot run code when it is loaded;
  3. content: required keys and types, services/features equal to the code's SERVICES/FEATURES
     (same order), lookback/horizon/window_s/threshold equal to the manifest, threshold finite
     and between 0 and 1, scaler (N, F) and adjacency (N, N) finite, and the weights load into
     the model with strict=True.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import torch

from traceguard.data.dataset import FEATURES, SERVICES
from traceguard.serve.manifest import ManifestError, read_manifest, sha256_file


class ModelValidationError(RuntimeError):
    """The bundle is missing, does not match its manifest, or is not usable by this code."""


def _safe_globals() -> list:
    """numpy objects a bundle may contain (arrays + dtypes), under numpy 1.x and 2.x names."""
    from numpy._core.multiarray import _reconstruct, scalar

    allowed: list = [_reconstruct, scalar, np.ndarray, np.dtype,
                     (_reconstruct, "numpy.core.multiarray._reconstruct"),
                     (scalar, "numpy.core.multiarray.scalar")]
    for dt in (np.float32, np.float64, np.int64, np.int32, np.bool_):
        allowed.append(type(np.dtype(dt)))
    return allowed


def load_bundle_file(path: Path) -> dict:
    """torch.load with weights_only=True (no arbitrary code) and the numpy allowlist."""
    path = Path(path)
    if not path.is_file():
        raise ModelValidationError(f"bundle {path} not found")
    try:
        with torch.serialization.safe_globals(_safe_globals()):
            bundle = torch.load(path, map_location="cpu", weights_only=True)
    except Exception as e:
        raise ModelValidationError(f"bundle {path} cannot be loaded safely "
                                   f"(weights_only=True): {type(e).__name__}: {e}"[:500]) from None
    if not isinstance(bundle, dict):
        raise ModelValidationError(f"bundle must be a dict, got {type(bundle).__name__}")
    return bundle


_TYPES = {"name": str, "threshold": (int, float), "lookback": int, "horizon": int,
          "window_s": int, "use_graph": bool, "adj": np.ndarray, "scaler_med": np.ndarray,
          "scaler_scale": np.ndarray, "slo": dict, "services": list, "features": list,
          "state_dict": dict}


def _first_difference(got: list, want: list) -> str:
    for i, (g, w) in enumerate(zip(got, want, strict=False)):
        if g != w:
            return f"index {i}: bundle {g!r}, code {w!r}"
    return f"length: bundle {len(got)}, code {len(want)}"


def _finite_array(b: dict, key: str, shape: tuple) -> np.ndarray:
    a = b[key]
    if a.shape != shape:
        raise ModelValidationError(f"bundle {key} shape {a.shape} != expected {shape}")
    if not np.issubdtype(a.dtype, np.number) or not np.all(np.isfinite(a)):
        raise ModelValidationError(f"bundle {key} must contain finite numbers")
    return a


def validate_bundle(b: dict, manifest: dict | None = None) -> None:
    """Check a loaded bundle against the code (and the manifest when given)."""
    missing = [k for k in _TYPES if k not in b]
    if missing:
        raise ModelValidationError(f"bundle misses required keys: {', '.join(missing)}")
    for key, typ in _TYPES.items():
        bad_bool = typ is not bool and isinstance(b[key], bool)
        if not isinstance(b[key], typ) or bad_bool:
            raise ModelValidationError(f"bundle {key} has type {type(b[key]).__name__}")
    if list(b["services"]) != SERVICES:
        raise ModelValidationError("bundle services differ from the code's SERVICES order "
                                   f"({_first_difference(list(b['services']), SERVICES)})")
    if list(b["features"]) != FEATURES:
        raise ModelValidationError("bundle features differ from the code's FEATURES order "
                                   f"({_first_difference(list(b['features']), FEATURES)})")
    for key in ("lookback", "horizon", "window_s"):
        if b[key] <= 0:
            raise ModelValidationError(f"bundle {key} must be positive, got {b[key]}")
    t = float(b["threshold"])
    if not math.isfinite(t) or not 0.0 < t < 1.0:
        raise ModelValidationError(f"bundle threshold must be finite and in (0, 1), got {t}")
    n, f = len(SERVICES), len(FEATURES)
    _finite_array(b, "scaler_med", (n, f))
    scale = _finite_array(b, "scaler_scale", (n, f))
    if np.any(scale <= 0):
        raise ModelValidationError("bundle scaler_scale must be > 0 everywhere")
    _finite_array(b, "adj", (n, n))
    for key in ("p99_ms", "error_rate", "min_count"):
        v = b["slo"].get(key)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
            raise ModelValidationError(f"bundle slo.{key} must be a finite number")
    if manifest is None:
        return
    for key in ("lookback", "horizon", "window_s", "services", "features"):
        if manifest[key] != (list(b[key]) if isinstance(b[key], list) else b[key]):
            raise ModelValidationError(f"bundle {key} does not match the manifest")
    if not math.isclose(float(manifest["threshold"]), t, rel_tol=1e-9, abs_tol=1e-12):
        raise ModelValidationError("bundle threshold does not match the manifest")


def build_model(b: dict):
    """The CallGraphTransformer with the bundle's weights (strict load), in eval mode."""
    from traceguard.models.neural import CallGraphTransformer

    try:
        model = CallGraphTransformer(len(b["services"]), len(b["features"]), b["lookback"],
                                     torch.from_numpy(np.asarray(b["adj"], dtype=np.float32)),
                                     use_graph=b["use_graph"])
        model.load_state_dict(b["state_dict"], strict=True)
    except Exception as e:
        raise ModelValidationError(f"bundle weights do not fit the model: "
                                   f"{type(e).__name__}: {e}"[:500]) from None
    model.eval()
    return model


@dataclass
class LoadedBundle:
    bundle: dict
    model: object
    sha256: str
    manifest: dict | None


def load_verified(bundle_path: Path, manifest_path: Path | None = None,
                  require_manifest: bool = False) -> LoadedBundle:
    """Verify the checksum (when a manifest exists), unpickle safely, validate, build the model.

    Without a manifest file the checksum cannot be checked: that is an error when
    `require_manifest` is true (TG_MODEL_REQUIRED) and only a warning for the caller otherwise.
    """
    bundle_path = Path(bundle_path)
    if not bundle_path.is_file():
        raise ModelValidationError(f"bundle {bundle_path} not found")
    manifest = None
    if manifest_path is not None and Path(manifest_path).is_file():
        try:
            manifest = read_manifest(Path(manifest_path))
        except ManifestError as e:
            raise ModelValidationError(str(e)) from None
    elif require_manifest:
        raise ModelValidationError(f"manifest {manifest_path} not found; generate it with "
                                   "python -m traceguard.serve.manifest <bundle>")
    sha = sha256_file(bundle_path)
    if manifest is not None and sha != manifest["sha256"]:
        raise ModelValidationError(f"bundle sha256 {sha[:12]}... does not match the manifest "
                                   f"({manifest['sha256'][:12]}...); the file was changed or "
                                   "the manifest is stale")
    bundle = load_bundle_file(bundle_path)
    validate_bundle(bundle, manifest)
    return LoadedBundle(bundle, build_model(bundle), sha, manifest)
