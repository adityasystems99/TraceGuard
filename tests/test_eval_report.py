"""make eval: per-incident leads, buckets, and the no-data path (fresh clone)."""

import numpy as np

from traceguard import eval_report as E
from traceguard.evaluation import event_metrics, incident_leads


def test_incident_leads_match_event_metrics():
    #        windows: 0 1 2 3 4 5 6 7 8 9 10 11
    failing = np.array([0, 0, 0, 0, 1, 1, 0, 0, 0, 0, 1, 1])
    score = np.array([0, 0, 9, 9, 9, 9, 0, 0, 0, 0, 0, 0], dtype=float)
    valid = np.ones(12, dtype=bool)
    leads = incident_leads(score, failing, valid, threshold=5, horizon=3, window_s=10)
    # incident at 4: first alert inside [1, 4) is window 2 -> 20 s; incident at 10: missed
    assert leads == [20, None]
    ev = event_metrics(score, failing, valid, 5, 3, 10)
    assert ev["incidents_warned"] == 1 and ev["incidents"] == 2


def test_incident_without_valid_horizon_is_skipped():
    failing = np.array([0, 0, 1, 1])
    valid = np.array([False, False, True, True])
    assert incident_leads(np.ones(4), failing, valid, 0.5, 2, 10) == []


def test_buckets():
    assert E.bucket(None) == "missed"
    assert E.bucket(10) == "10-20 s" and E.bucket(40) == "30-40 s" and E.bucket(60) == "50-60 s"
    assert E.bucket(90) == "90 s"  # outside the configured buckets: shown as is, never dropped


def test_missing_data_is_skipped_not_filled():
    assert "skipped" in E.early_warning("no-such-run")
    rc = E.root_cause("no-such-run", [])
    assert "skipped" in rc["rules"] and rc["live_agent"] == []


def test_agent_rows_count_verified_statements():
    inc = {"id": "inc-1", "opened_at": 100.0, "alert": {"window_start": 70.0},
           "approvals": [{"status": "pending"}],
           "brief": {"planner": "deterministic", "severity": "SEV2",
                     "likely_root_cause": {"service": "a", "claims": [{}, {}]},
                     "recommended_actions": [{}], "removed_claims": [{}],
                     "affected_customers_estimate": {"value": None}, "evidence": []},
           "audit": [{"kind": "tool_call", "ts": 101, "payload": {}},
                     {"kind": "decision", "ts": 105.0, "payload": {"event": "brief_posted"}}]}
    row = E.agent([inc])["incidents"][0]
    assert row["statements_kept"] == 1 + 2 + 1  # summary + claims + action; no estimate value
    assert row["statements_removed"] == 1 and row["tool_calls"] == 1
    assert row["seconds_open_to_brief"] == 5.0 and row["seconds_alert_window_to_brief"] == 35.0
