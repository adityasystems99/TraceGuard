from traceguard.demo import summarize


def _p(w, prob, alert, breach):
    return {"window_start": w, "failure_probability": prob, "alert": alert,
            "slo_breach_now": breach}


def test_summarize_ignores_pre_fault_alerts_and_finds_sustained_run():
    tl = [
        _p(0, 0.01, True, False),    # ends at 10, before the fault starts at 15: ignored
        _p(10, 0.01, True, False),   # ends at 20 > 15: first alert after the fault
        _p(20, 0.00, False, False),  # gap: the flicker ends
        _p(30, 0.20, True, False),   # sustained run starts here
        _p(40, 0.70, True, False),   # confident
        _p(50, 0.90, True, True),    # first breach (incident = 2 consecutive windows)
        _p(60, 0.90, True, True),
    ]
    s = summarize(tl, fault_start=15)
    assert s["first_breach_window"] == 50
    assert s["first_alert_lead_s"] == 40
    assert s["sustained_alert_lead_s"] == 20
    assert s["confident_alert_lead_s"] == 10


def test_summarize_no_breach():
    s = summarize([_p(0, 0.9, True, False)], fault_start=0)
    assert s == {"first_breach_window": None, "first_single_breach_window": None}


def test_summarize_one_window_blip_is_not_an_incident():
    tl = [_p(0, 0.0, False, True),   # one-window p99 blip
          _p(10, 0.0, False, False),
          _p(20, 0.3, True, False),
          _p(30, 0.9, True, True),
          _p(40, 0.9, True, True)]
    s = summarize(tl, fault_start=0)
    assert s["first_single_breach_window"] == 0
    assert s["first_breach_window"] == 30
    assert s["sustained_alert_lead_s"] == 10
