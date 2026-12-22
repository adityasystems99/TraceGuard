"""The Helm chart ships the same alert rules as the Compose Prometheus: the files must not drift."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_compose_and_helm_alert_rules_are_identical():
    compose = ROOT / "deploy/prometheus/rules/traceguard-alerts.yml"
    helm = ROOT / "deploy/helm/traceguard/files/traceguard-alerts.yml"
    assert compose.read_bytes() == helm.read_bytes(), f"{helm} must be an exact copy of {compose}"
