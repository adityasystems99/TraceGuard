"""Model bundle manifest, checksum-before-load, safe unpickling and strict validation."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import torch

from traceguard.serve import manifest as MF
from traceguard.serve.app import Service, model_exit_code
from traceguard.serve.bundle import (
    ModelValidationError,
    load_bundle_file,
    load_verified,
    validate_bundle,
)
from traceguard.serve.config import MODEL_EXIT_CODE, load
from traceguard.serve.predictor import Predictor

ROOT = Path(__file__).resolve().parents[1]
COMMITTED = ROOT / "deploy" / "model" / "bundle.pt"


@pytest.fixture()
def good(tmp_path):
    """A copy of the committed bundle + manifest in a temp folder."""
    b = tmp_path / "bundle.pt"
    shutil.copy(COMMITTED, b)
    shutil.copy(COMMITTED.with_suffix(".json"), tmp_path / "bundle.json")
    return b


def save_variant(tmp_path, change) -> Path:
    """Re-save the committed bundle with `change(bundle)` applied and a matching manifest
    (so the checksum passes and the content check is what fails)."""
    b = load_bundle_file(COMMITTED)
    change(b)
    path = tmp_path / "variant.pt"
    torch.save(b, path)
    m = MF.build_manifest({**load_bundle_file(COMMITTED), "name": "variant"}, MF.sha256_file(path))
    MF.write_manifest(m, path.with_suffix(".json"))
    return path


def test_committed_bundle_and_manifest_pass():
    loaded = load_verified(COMMITTED, COMMITTED.with_suffix(".json"), require_manifest=True)
    m = json.loads(COMMITTED.with_suffix(".json").read_text(encoding="utf-8"))
    assert loaded.sha256 == m["sha256"] == MF.sha256_file(COMMITTED)
    assert loaded.manifest["lookback"] == loaded.bundle["lookback"] == 18
    assert loaded.model is not None


def test_weights_only_refuses_code_objects(tmp_path):
    path = tmp_path / "evil.pt"
    torch.save({"x": Evil()}, path)
    with pytest.raises(ModelValidationError, match="weights_only=True"):
        load_bundle_file(path)
    assert not (tmp_path / "pwned").exists()


class Evil:
    def __reduce__(self):
        return (os.mkdir, (str(Path(__file__).parent / "pwned-should-not-exist"),))


def test_tampered_bundle_fails_checksum_before_unpickling(good, monkeypatch):
    with open(good, "ab") as f:
        f.write(b"\0")
    called = []
    monkeypatch.setattr("traceguard.serve.bundle.load_bundle_file", lambda p: called.append(p))
    with pytest.raises(ModelValidationError, match="does not match the manifest"):
        load_verified(good, good.with_suffix(".json"))
    assert called == []  # never unpickled


def test_tampered_manifest_checksum(good):
    m = json.loads(good.with_suffix(".json").read_text(encoding="utf-8"))
    m["sha256"] = "0" * 64
    good.with_suffix(".json").write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(ModelValidationError, match="sha256 .* does not match the manifest"):
        load_verified(good, good.with_suffix(".json"))


def test_wrong_feature_order(tmp_path):
    def swap(b):
        b["features"] = [b["features"][1], b["features"][0], *b["features"][2:]]
    path = save_variant(tmp_path, swap)
    with pytest.raises(ModelValidationError,
                       match=r"features differ from the code's FEATURES order \(index 0: "
                             r"bundle 'srv_err', code 'srv_count'\)"):
        load_verified(path, path.with_suffix(".json"))


@pytest.mark.parametrize("value", [1.5, 0.0, float("nan"), float("inf")])
def test_bad_threshold(tmp_path, value):
    path = save_variant(tmp_path, lambda b: b.update(threshold=value))
    with pytest.raises(ModelValidationError, match=r"threshold must be finite and in \(0, 1\)"):
        load_verified(path, None)


def test_missing_key(tmp_path):
    path = save_variant(tmp_path, lambda b: b.pop("scaler_med"))
    with pytest.raises(ModelValidationError, match="misses required keys: scaler_med"):
        load_verified(path, path.with_suffix(".json"))


def test_bad_scaler_shape_and_non_finite(tmp_path):
    path = save_variant(tmp_path, lambda b: b.update(scaler_med=np.zeros((3, 3), np.float32)))
    with pytest.raises(ModelValidationError, match=r"scaler_med shape \(3, 3\)"):
        load_verified(path, None)
    adj = load_bundle_file(COMMITTED)["adj"].copy()
    adj[0, 0] = np.nan
    path = save_variant(tmp_path, lambda b: b.update(adj=adj))
    with pytest.raises(ModelValidationError, match="adj must contain finite numbers"):
        load_verified(path, None)


def test_weights_must_load_strictly(tmp_path):
    def drop(b):
        b["state_dict"] = dict(b["state_dict"])
        b["state_dict"].pop(next(iter(b["state_dict"])))
    path = save_variant(tmp_path, drop)
    with pytest.raises(ModelValidationError, match="weights do not fit the model"):
        load_verified(path, None)


def test_manifest_mismatch(good):
    m = json.loads(good.with_suffix(".json").read_text(encoding="utf-8"))
    m["lookback"] = 12
    good.with_suffix(".json").write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(ModelValidationError, match="lookback does not match the manifest"):
        load_verified(good, good.with_suffix(".json"))


def test_malformed_manifest(good):
    good.with_suffix(".json").write_text('{"schema_version": 1}', encoding="utf-8")
    with pytest.raises(ModelValidationError, match="'name' must be a non-empty string"):
        load_verified(good, good.with_suffix(".json"))


def test_manifest_required_only_when_asked(good):
    good.with_suffix(".json").unlink()
    with pytest.raises(ModelValidationError, match="manifest .* not found"):
        load_verified(good, good.with_suffix(".json"), require_manifest=True)
    assert load_verified(good, good.with_suffix(".json")).manifest is None


def test_validate_bundle_rejects_wrong_types():
    b = load_bundle_file(COMMITTED)
    with pytest.raises(ModelValidationError, match="lookback has type bool"):
        validate_bundle({**b, "lookback": True})


def test_manifest_cli_is_reproducible(good, capsys):
    out1, out2 = good.parent / "m1.json", good.parent / "m2.json"
    MF.main([str(good), "--out", str(out1), "--source-run", "full"])
    MF.main([str(good), "--out", str(out2), "--source-run", "full"])
    assert out1.read_bytes() == out2.read_bytes()
    m = json.loads(out1.read_text(encoding="utf-8"))
    assert "created_at" not in m and m["version"] == m["sha256"][:12]
    assert m["sha256"] == MF.sha256_file(good)
    MF.main([str(good), "--out", str(out1), "--created-at", "2026-12-17T00:00:00Z"])
    assert json.loads(out1.read_text(encoding="utf-8"))["created_at"] == "2026-12-17T00:00:00Z"


def test_committed_manifest_is_current():
    """CI guard: re-exporting the bundle without regenerating bundle.json is caught."""
    m = MF.read_manifest(COMMITTED.with_suffix(".json"))
    assert m["sha256"] == MF.sha256_file(COMMITTED)


def test_predictor_falls_back_with_clear_reason(tmp_path):
    p = Predictor(tmp_path / "missing.pt")
    assert p.mode == "fallback" and "not found" in p.load_error


# ---------- TG_MODEL_REQUIRED
def test_model_exit_code_decision(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_BUNDLE", str(tmp_path / "missing.pt"))
    monkeypatch.setenv("TG_MODEL_REQUIRED", "1")
    cfg = load()
    assert model_exit_code(Predictor(cfg.bundle), cfg) == MODEL_EXIT_CODE == 3
    monkeypatch.setenv("TG_MODEL_REQUIRED", "0")
    assert model_exit_code(Predictor(cfg.bundle), load()) is None
    monkeypatch.setenv("TG_ENV", "staging")  # default flips to required in staging/prod
    assert load().model_required


def test_required_model_stops_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_BUNDLE", str(tmp_path / "missing.pt"))
    monkeypatch.setenv("TG_MODEL_REQUIRED", "true")
    monkeypatch.setenv("TG_CONSUME", "0")
    service = Service(load())
    with pytest.raises(SystemExit) as e:
        service.check_model()
    assert e.value.code == 3


def test_required_model_process_exits_3(tmp_path):
    """The real process: uvicorn exits with code 3 and logs the reason as JSON."""
    env = {**os.environ, "TG_BUNDLE": str(tmp_path / "missing.pt"), "TG_MODEL_REQUIRED": "1",
           "TG_CONSUME": "0", "PYTHONPATH": str(ROOT)}
    r = subprocess.run([sys.executable, "-m", "uvicorn", "traceguard.serve.app:app",
                        "--host", "127.0.0.1", "--port", "0"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 3, r.stderr[-2000:]
    line = next(json.loads(x) for x in r.stderr.splitlines()
                if x.startswith("{") and "TG_MODEL_REQUIRED" in x)
    assert line["level"] == "ERROR" and line["exit_code"] == 3 and "not found" in line["error"]
