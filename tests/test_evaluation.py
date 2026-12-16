import numpy as np

from traceguard.evaluation import choose_threshold, event_metrics, incident_starts, window_metrics


def test_incident_starts():
    f = np.array([0, 1, 1, 0, 0, 1, 0, 1, 1])
    assert incident_starts(f).tolist() == [1, 5, 7]


def test_window_metrics_perfect_and_threshold():
    y = np.array([0, 0, 1, 1])
    s = np.array([0.1, 0.2, 0.8, 0.9])
    m = window_metrics(y, s, 0.5)
    assert m["pr_auc"] == 1.0 and m["f1"] == 1.0
    assert 0.2 < choose_threshold(y, s) <= 0.8


def test_event_metrics_lead_time_and_false_alarm():
    # windows:   0  1  2  3  4  5  6  7  8  9
    failing = np.array([0, 0, 0, 0, 1, 1, 0, 0, 0, 0], dtype=bool)
    score = np.array([0, 0.9, 0, 0.9, 0, 0, 0, 0, 0, 0.9])
    valid = np.ones(10, dtype=bool)
    m = event_metrics(score, failing, valid, threshold=0.5, horizon=2, window_s=10)
    assert m["incidents"] == 1 and m["incidents_warned"] == 1
    assert m["median_lead_s"] == 10  # alert at window 3, incident starts at 4
    # alert at 1 is 3 windows before the incident (outside horizon 2): a false alarm; so is 9.
    assert m["false_alarms"] == 2
    assert m["alert_onsets"] == 3


def test_event_metrics_missed_incident():
    failing = np.array([0, 0, 1, 1], dtype=bool)
    m = event_metrics(np.zeros(4), failing, np.ones(4, dtype=bool), 0.5, 2, 10)
    assert m["incident_recall"] == 0.0 and m["median_lead_s"] is None


def test_time_to_failure_and_mae():
    from traceguard.evaluation import time_to_failure, ttf_metrics

    failing = np.array([0, 0, 0, 1, 1, 0], dtype=bool)
    ttf = time_to_failure(failing, window_s=10, max_windows=2)
    assert np.isnan(ttf[0]) and ttf[1] == 20 and ttf[2] == 10 and ttf[3] == 10
    m = ttf_metrics(np.array([0, 25, 10, 10, 0, 0.0]), ttf, np.ones(6, bool), naive_s=15)
    assert m["ttf_n"] == 3 and abs(m["ttf_mae_s"] - 5 / 3) < 1e-9


def test_root_cause_accuracy_uses_suspect_at_first_alert():
    from traceguard.data.dataset import FEATURES, SERVICES
    from traceguard.evaluation import root_cause_metrics

    T, N, F = 8, len(SERVICES), len(FEATURES)
    X = np.zeros((T, N, F))
    cart = SERVICES.index("cartservice")
    X[3, cart, FEATURES.index("in_p95")] = 9.0      # cart looks abnormal at the alert
    failing = np.array([0, 0, 0, 0, 1, 1, 0, 0], dtype=bool)
    score = np.array([0, 0, 0, 0.9, 0, 0, 0, 0])
    ep = np.array([-1, -1, 0, 0, 0, 0, -1, -1])
    m = root_cause_metrics(score, failing, np.ones(T, bool), 0.5, 2, X, ep, ["cartservice"],
                           SERVICES)
    assert m["root_cause_n"] == 1 and m["root_cause_accuracy"] == 1.0
