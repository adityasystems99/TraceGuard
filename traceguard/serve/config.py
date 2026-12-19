"""Settings of the inference service, read from env vars at startup.

  TG_ROLE              all (default: consume spans + publish + serve, the local compose setup)
                       | predictor (consume spans + publish; one active replica per partition)
                       | api (serve HTTP from the traceguard.risk topic; no span consumption)
  TG_BUNDLE            model bundle (default deploy/model/bundle.pt)
  TG_BUNDLE_MANIFEST   manifest JSON (default: the bundle path with .json)
  TG_MODEL_REQUIRED    exit with code 3 when the bundle is missing/invalid instead of serving
                       with the fallback rule (default: true in staging/prod, false in dev/test)
  TG_CONSUME=0         do not start the Kafka thread (tests); TG_PUBLISH=0: do not publish
  TG_HISTORY_WINDOWS   predictions kept for GET /history (default 360 = 1 hour of 10 s windows)
  TG_PIPELINE_STALL_S  silence on the span stream after which windows stop (default 30)
  TG_MAX_BODY_BYTES    largest accepted request body (default 1_000_000; larger -> 413)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from traceguard.settings import (
    ConfigError,
    env_bool,
    env_float,
    env_int,
    env_str,
    is_production_like,
)

ROLES = ("all", "predictor", "api")
MODEL_EXIT_CODE = 3
DEFAULT_BUNDLE = "deploy/model/bundle.pt"


@dataclass(frozen=True)
class ServeConfig:
    role: str
    bundle: Path
    manifest: Path
    model_required: bool
    consume: bool
    publish: bool
    history_windows: int
    pipeline_stall_s: float
    max_body_bytes: int

    @property
    def component(self) -> str:
        """Kafka client/metric component name: 'serve' for the all-in-one role."""
        return "serve" if self.role == "all" else self.role

    @property
    def consumes_spans(self) -> bool:
        return self.consume and self.role in ("all", "predictor")

    @property
    def reads_risk(self) -> bool:
        return self.consume and self.role == "api"


def role() -> str:
    value = (env_str("TG_ROLE", "all") or "all").lower()
    if value not in ROLES:
        raise ConfigError(f"TG_ROLE must be one of {', '.join(ROLES)}, got {value!r}")
    return value


def load() -> ServeConfig:
    bundle = Path(env_str("TG_BUNDLE", DEFAULT_BUNDLE))
    manifest = Path(env_str("TG_BUNDLE_MANIFEST") or bundle.with_suffix(".json"))
    # A production-like deployment must never silently downgrade to the fallback detector.
    # Keep TG_MODEL_REQUIRED configurable for local development and tests only; an explicit
    # false value must not weaken the staging/production safety contract.
    model_required = (True if is_production_like()
                      else env_bool("TG_MODEL_REQUIRED", False))
    cfg = ServeConfig(role=role(), bundle=bundle, manifest=manifest,
                      model_required=model_required,
                      consume=env_bool("TG_CONSUME", True),
                      publish=env_bool("TG_PUBLISH", True),
                      history_windows=env_int("TG_HISTORY_WINDOWS", 360),
                      pipeline_stall_s=env_float("TG_PIPELINE_STALL_S", 30.0),
                      max_body_bytes=env_int("TG_MAX_BODY_BYTES", 1_000_000))
    if cfg.history_windows < 1:
        raise ConfigError("TG_HISTORY_WINDOWS must be at least 1")
    if cfg.pipeline_stall_s <= 0:
        raise ConfigError("TG_PIPELINE_STALL_S must be positive")
    if cfg.max_body_bytes < 1024:
        raise ConfigError("TG_MAX_BODY_BYTES must be at least 1024")
    return cfg
