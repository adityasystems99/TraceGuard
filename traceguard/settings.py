"""Configuration from environment variables, shared by every TraceGuard service.

TG_ENV names the environment: dev (default), test, staging or prod. Staging and prod are
"production-like": they refuse insecure settings at startup (see validate_common), while dev and
test keep today's convenient local defaults.

Secrets can come from a mounted file: env_secret("TG_DATABASE_URL") reads the path in
TG_DATABASE_URL_FILE first and only then the plain TG_DATABASE_URL variable.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

ENVIRONMENTS = ("dev", "test", "staging", "prod")
AUTH_MODES = ("none", "oidc")
CONFIG_EXIT_CODE = 2

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class ConfigError(RuntimeError):
    """Invalid or insecure configuration. The message names the variable, never a secret."""


def env_str(name: str, default: str | None = None) -> str | None:
    """The variable's value with surrounding spaces removed; `default` when unset or blank."""
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def env_int(name: str, default: int) -> int:
    value = env_str(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from None


def env_float(name: str, default: float) -> float:
    value = env_str(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        raise ConfigError(f"{name} must be a number, got {value!r}") from None


def env_bool(name: str, default: bool = False) -> bool:
    """1/true/yes/on are true, 0/false/no/off are false (any case); anything else is an error."""
    value = env_str(name)
    if value is None:
        return default
    if value.lower() in _TRUE:
        return True
    if value.lower() in _FALSE:
        return False
    raise ConfigError(f"{name} must be one of 1/true/yes/on or 0/false/no/off, got {value!r}")


def env_list(name: str, default: str = "") -> list[str]:
    """Comma-separated list: items are stripped and empty items dropped."""
    raw = os.environ.get(name)
    if raw is None:
        raw = default
    return [item.strip() for item in raw.split(",") if item.strip()]


def env_secret(name: str, default: str | None = None) -> str | None:
    """A secret from the file named by `<name>_FILE` (preferred) or from `<name>` itself.

    The file content is stripped of surrounding whitespace (a trailing newline is common).
    The secret value itself never appears in an error message.
    """
    path = env_str(f"{name}_FILE")
    if path is not None:
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise ConfigError(f"{name}_FILE points to a file that cannot be read "
                              f"({type(e).__name__})") from None
        if not value:
            raise ConfigError(f"{name}_FILE points to an empty file")
        return value
    return env_str(name, default)


def tg_env() -> str:
    value = (env_str("TG_ENV", "dev") or "dev").lower()
    if value not in ENVIRONMENTS:
        raise ConfigError(f"TG_ENV must be one of {', '.join(ENVIRONMENTS)}, got {value!r}")
    return value


def is_production_like() -> bool:
    """True in staging and prod, where insecure settings are refused."""
    return tg_env() in ("staging", "prod")


def auth_mode() -> str:
    """TG_AUTH_MODE: none (default) or oidc. validate_common() requires oidc in staging/prod."""
    value = (env_str("TG_AUTH_MODE", "none") or "none").lower()
    if value not in AUTH_MODES:
        raise ConfigError(f"TG_AUTH_MODE must be one of {', '.join(AUTH_MODES)}, got {value!r}")
    return value


def docs_enabled() -> bool:
    """TG_DOCS_ENABLED: serve /docs, /redoc and /openapi.json. Default: on only in dev/test."""
    return env_bool("TG_DOCS_ENABLED", not is_production_like())


def validate_common(kafka: bool = True) -> None:
    """Check the settings every service shares; raise ConfigError on the first problem.

    Always: TG_ENV, TG_AUTH_MODE and the Kafka security protocol must be known values.
    In staging/prod additionally: TG_AUTH_MODE must be oidc; TG_CORS_ORIGINS must list explicit
    origins (not empty, no "*"); Kafka must not be PLAINTEXT/SASL_PLAINTEXT unless
    TG_KAFKA_ALLOW_PLAINTEXT is true. Pass kafka=False for a process that does not use Kafka.
    """
    from traceguard import kafka_io  # local import: kafka_io itself imports this module

    production = is_production_like()
    mode = auth_mode()
    protocol = kafka_io.security_protocol() if kafka else None
    if not production:
        return
    env = tg_env()
    if mode != "oidc":
        raise ConfigError(f"TG_AUTH_MODE must be 'oidc' when TG_ENV={env} (got {mode!r})")
    origins = env_list("TG_CORS_ORIGINS")
    if not origins:
        raise ConfigError(f"TG_CORS_ORIGINS must list the allowed origins when TG_ENV={env}")
    if "*" in origins:
        raise ConfigError(f"TG_CORS_ORIGINS must not contain '*' when TG_ENV={env}")
    if protocol is not None:
        kafka_io.check_plaintext_allowed(protocol)


def validate_or_exit(log: logging.Logger, *extra_checks, kafka: bool = True) -> None:
    """Startup helper: run validate_common() and any extra check callables.

    On ConfigError log the message as JSON at ERROR and exit with CONFIG_EXIT_CODE (2), so a
    misconfigured pod crash-loops visibly instead of serving insecurely.
    """
    try:
        validate_common(kafka=kafka)
        for check in extra_checks:
            check()
    except ConfigError as e:
        log.error("invalid configuration: %s", e, extra={"event": "config_error"})
        raise SystemExit(CONFIG_EXIT_CODE) from None
