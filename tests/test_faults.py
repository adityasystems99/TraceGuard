import json

import pytest

from traceguard.faults import injector
from traceguard.faults.injector import FAULTS, SEEN_TYPES, UNSEEN_TYPES, build_manifest


def test_seen_and_unseen_are_disjoint_and_complete():
    assert not set(SEEN_TYPES) & set(UNSEEN_TYPES)
    assert set(SEEN_TYPES) | set(UNSEEN_TYPES) == set(FAULTS)


@pytest.mark.parametrize("name", sorted(FAULTS))
def test_manifest_targets_one_service(name):
    m = build_manifest(FAULTS[name], 0, "cartservice", "tg-x-s0")
    assert m["kind"] == FAULTS[name].kind
    assert m["metadata"]["labels"] == {"traceguard": "fault"}
    assert m["spec"]["selector"]["labelSelectors"] == {"app": "cartservice"}


def test_delay_stages_ramp_up():
    ms = [int(s["latency"].removesuffix("ms")) for s in FAULTS["net-delay"].stages]
    assert ms == sorted(ms)


def test_run_episode_logs_stages_and_cleans_up(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(injector, "apply", lambda m: calls.append(("apply", m["metadata"]["name"])))
    monkeypatch.setattr(injector, "delete", lambda k, n: calls.append(("delete", n)))
    log = tmp_path / "f.jsonl"
    injector.run_episode("net-delay", "frontend", "e1", log, max_stages=2, sleep=lambda s: None)
    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert [e["event"] for e in events] == ["episode_start", "stage", "stage", "episode_end"]
    assert calls[-1] == ("delete", "tg-e1-s1")  # last stage always removed
