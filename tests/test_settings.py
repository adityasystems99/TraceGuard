import logging

import pytest

from traceguard import settings
from traceguard.settings import ConfigError

_VARS = ("TG_ENV", "TG_AUTH_MODE", "TG_CORS_ORIGINS", "TG_KAFKA_SECURITY_PROTOCOL",
         "TG_KAFKA_ALLOW_PLAINTEXT", "TG_DOCS_ENABLED")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)


def secure_prod(monkeypatch):
    monkeypatch.setenv("TG_ENV", "prod")
    monkeypatch.setenv("TG_AUTH_MODE", "oidc")
    monkeypatch.setenv("TG_CORS_ORIGINS", "https://traceguard.example.com")
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", "SASL_SSL")


def test_env_helpers(monkeypatch):
    monkeypatch.setenv("X_STR", "  hello ")
    monkeypatch.setenv("X_BLANK", "   ")
    monkeypatch.setenv("X_INT", "42")
    monkeypatch.setenv("X_FLOAT", "2.5")
    monkeypatch.setenv("X_LIST", " a, b ,,c ,")
    assert settings.env_str("X_STR") == "hello"
    assert settings.env_str("X_BLANK", "d") == "d"
    assert settings.env_str("X_MISSING") is None
    assert settings.env_int("X_INT", 1) == 42 and settings.env_int("X_MISSING", 7) == 7
    assert settings.env_float("X_FLOAT", 1.0) == 2.5
    assert settings.env_list("X_LIST") == ["a", "b", "c"]
    assert settings.env_list("X_MISSING", "x,y") == ["x", "y"]


@pytest.mark.parametrize("value,expected", [("1", True), ("TRUE", True), ("yes", True),
                                            ("on", True), ("0", False), ("false", False),
                                            ("No", False), ("off", False)])
def test_env_bool(monkeypatch, value, expected):
    monkeypatch.setenv("X_BOOL", value)
    assert settings.env_bool("X_BOOL") is expected


def test_invalid_values_name_the_variable(monkeypatch):
    monkeypatch.setenv("X_INT", "many")
    monkeypatch.setenv("X_BOOL", "maybe")
    with pytest.raises(ConfigError, match="X_INT"):
        settings.env_int("X_INT", 1)
    with pytest.raises(ConfigError, match="X_BOOL"):
        settings.env_bool("X_BOOL")


def test_env_secret_prefers_file(monkeypatch, tmp_path):
    secret = tmp_path / "db-url"
    secret.write_text("postgresql://from-file\n", encoding="utf-8")
    monkeypatch.setenv("TG_DATABASE_URL", "postgresql://from-env")
    assert settings.env_secret("TG_DATABASE_URL") == "postgresql://from-env"
    monkeypatch.setenv("TG_DATABASE_URL_FILE", str(secret))
    assert settings.env_secret("TG_DATABASE_URL") == "postgresql://from-file"


def test_env_secret_unreadable_file_does_not_leak(monkeypatch, tmp_path):
    monkeypatch.setenv("TG_DATABASE_URL_FILE", str(tmp_path / "missing"))
    with pytest.raises(ConfigError, match="TG_DATABASE_URL_FILE"):
        settings.env_secret("TG_DATABASE_URL")
    empty = tmp_path / "empty"
    empty.write_text("\n", encoding="utf-8")
    monkeypatch.setenv("TG_DATABASE_URL_FILE", str(empty))
    with pytest.raises(ConfigError, match="empty"):
        settings.env_secret("TG_DATABASE_URL")
    monkeypatch.delenv("TG_DATABASE_URL_FILE")
    assert settings.env_secret("TG_DATABASE_URL", "default") == "default"


def test_tg_env(monkeypatch):
    assert settings.tg_env() == "dev" and not settings.is_production_like()
    monkeypatch.setenv("TG_ENV", "Staging")
    assert settings.tg_env() == "staging" and settings.is_production_like()
    monkeypatch.setenv("TG_ENV", "production")
    with pytest.raises(ConfigError, match="TG_ENV"):
        settings.tg_env()


def test_docs_enabled_default_depends_on_env(monkeypatch):
    assert settings.docs_enabled()
    monkeypatch.setenv("TG_ENV", "prod")
    assert not settings.docs_enabled()
    monkeypatch.setenv("TG_DOCS_ENABLED", "true")
    assert settings.docs_enabled()


def test_validate_common_dev_defaults_pass():
    settings.validate_common()  # dev: auth none, CORS "*", plaintext Kafka are all fine


def test_validate_common_rejects_unknown_values_in_any_env(monkeypatch):
    monkeypatch.setenv("TG_AUTH_MODE", "basic")
    with pytest.raises(ConfigError, match="TG_AUTH_MODE"):
        settings.validate_common()
    monkeypatch.setenv("TG_AUTH_MODE", "none")
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", "TLS")
    with pytest.raises(ConfigError, match="TG_KAFKA_SECURITY_PROTOCOL"):
        settings.validate_common()


def test_validate_common_secure_prod_passes(monkeypatch):
    secure_prod(monkeypatch)
    settings.validate_common()


@pytest.mark.parametrize("env", ["staging", "prod"])
def test_validate_common_requires_oidc(monkeypatch, env):
    secure_prod(monkeypatch)
    monkeypatch.setenv("TG_ENV", env)
    monkeypatch.delenv("TG_AUTH_MODE")
    with pytest.raises(ConfigError, match="TG_AUTH_MODE"):
        settings.validate_common()


@pytest.mark.parametrize("origins", [None, "", "*", "https://a.example, *"])
def test_validate_common_requires_explicit_cors(monkeypatch, origins):
    secure_prod(monkeypatch)
    if origins is None:
        monkeypatch.delenv("TG_CORS_ORIGINS")
    else:
        monkeypatch.setenv("TG_CORS_ORIGINS", origins)
    with pytest.raises(ConfigError, match="TG_CORS_ORIGINS"):
        settings.validate_common()


@pytest.mark.parametrize("protocol", ["PLAINTEXT", "SASL_PLAINTEXT"])
def test_validate_common_plaintext_kafka(monkeypatch, protocol):
    secure_prod(monkeypatch)
    monkeypatch.setenv("TG_KAFKA_SECURITY_PROTOCOL", protocol)
    with pytest.raises(ConfigError, match="TG_KAFKA_ALLOW_PLAINTEXT"):
        settings.validate_common()
    settings.validate_common(kafka=False)  # a process without Kafka is not affected
    monkeypatch.setenv("TG_KAFKA_ALLOW_PLAINTEXT", "true")
    settings.validate_common()


def test_validate_or_exit_logs_and_exits(monkeypatch, caplog):
    secure_prod(monkeypatch)
    monkeypatch.setenv("TG_AUTH_MODE", "none")
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as exc:
        settings.validate_or_exit(logging.getLogger("test"))
    assert exc.value.code == settings.CONFIG_EXIT_CODE
    assert "TG_AUTH_MODE" in caplog.text


def test_validate_or_exit_runs_extra_checks(monkeypatch):
    def failing():
        raise ConfigError("TG_SOMETHING is wrong")
    with pytest.raises(SystemExit):
        settings.validate_or_exit(logging.getLogger("test"), failing)
    settings.validate_or_exit(logging.getLogger("test"), lambda: None)
