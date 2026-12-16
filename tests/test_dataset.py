import numpy as np
import pandas as pd

from traceguard.data import dataset as D


def toy_rows(n_windows=6):
    rows = []
    for w in range(n_windows):
        t = 1000 + 10 * w
        rows.append({"window_start": t, "kind": "svc", "name": "frontend", "count": 50,
                     "errors": 0, "error_rate": 0.0, "p50_ms": 20, "p95_ms": 100, "p99_ms": 150,
                     "mean_ms": 30, "max_ms": 200})
        rows.append({"window_start": t, "kind": "edge", "name": "frontend->cartservice",
                     "count": 10, "errors": 1, "error_rate": 0.1, "p50_ms": 5, "p95_ms": 9,
                     "p99_ms": 12, "mean_ms": 6, "max_ms": 15})
    return pd.DataFrame(rows).query("window_start != 1020")  # one missing window


def test_build_tensor_shapes_presence_and_edges():
    times, X, present, edges = D.build_tensor(toy_rows())
    assert X.shape == (6, len(D.SERVICES), len(D.FEATURES))
    assert present.tolist() == [True, True, False, True, True, True]
    fe, cart = D.SERVICES.index("frontend"), D.SERVICES.index("cartservice")
    assert X[0, fe, D.FEATURES.index("srv_p95")] == 100
    assert X[0, cart, D.FEATURES.index("in_count")] == 10
    assert X[0, fe, D.FEATURES.index("out_count")] == 10
    assert abs(X[0, cart, D.FEATURES.index("in_err")] - 0.1) < 1e-6
    assert D.adjacency_from_edges(edges)[fe, cart] == 1


def test_incidents_need_min_length():
    raw = np.array([0, 1, 0, 1, 1, 0, 1, 1, 1], dtype=bool)
    assert D.incidents_from_breach(raw, 2).astype(int).tolist() == [0, 0, 0, 1, 1, 0, 1, 1, 1]


def test_labels_look_ahead_only():
    failing = np.array([0, 0, 0, 0, 1, 1, 0, 0], dtype=bool)
    assert D.make_labels(failing, 2).tolist() == [0, 0, 1, 1, 1, 0, 0, 0]


def test_sample_mask_excludes_failing_and_incomplete_history():
    present = np.ones(10, dtype=bool)
    present[2] = False
    failing = np.zeros(10, dtype=bool)
    failing[6] = True
    m = D.sample_mask(present, failing, lookback=3, horizon=1)
    # t needs t-2..t+1 present: t=2,3,4 touch missing window 2 (t=1 also touches it)
    assert m.tolist() == [False, False, False, False, False, True, False, True, True, False]


def test_time_splits_are_ordered_with_gaps():
    s = D.time_splits(1000, (0.55, 0.15, 0.30), gap=24)
    tr, va, te = (np.flatnonzero(s[k]) for k in ("train", "val", "test"))
    assert tr.max() + 24 < va.min() and va.max() + 24 < te.min()
    assert not (s["train"] & s["val"]).any() and not (s["val"] & s["test"]).any()


def test_touches_marks_input_and_label_range():
    ftype = np.array([""] * 10, dtype=object)
    ftype[5] = "net-loss"
    hit = D.touches(np.zeros(10, int), ftype, {"net-loss"}, lookback=2, horizon=2)
    # window t touches 5 if 5 in (t-2, t+2]  ->  t in {3,4,5,6}
    assert np.flatnonzero(hit).tolist() == [3, 4, 5, 6]


def test_slo_derivation_and_breach():
    T = 200
    X = np.zeros((T, len(D.SERVICES), len(D.FEATURES)), dtype=np.float32)
    fe = D.SERVICES.index("frontend")
    X[:, fe, D.FEATURES.index("srv_p99")] = 100
    X[:, fe, D.FEATURES.index("srv_count")] = 50
    X[150, fe, D.FEATURES.index("srv_p99")] = 5000    # slow
    X[160, fe, D.FEATURES.index("srv_count")] = 0     # traffic collapse
    slo = D.derive_slo(X, np.arange(T) < 100, D.DatasetConfig())
    assert slo["p99_ms"] == 300  # 3 x median 100
    b = D.breach(X, slo)
    assert b[150] and b[160] and b.sum() == 2


def test_scaler_uses_training_rows_only():
    Z = np.zeros((4, 1, 1), dtype=np.float32)
    Z[:, 0, 0] = [1, 2, 3, 100]
    med, scale = D.fit_scaler(Z, np.array([True, True, True, False]))
    assert med[0, 0] == 2


def test_report_split_ranges_detect_overlap():
    import pytest

    from traceguard.data.report import split_time_ranges

    times = np.arange(0, 1000, 10)
    s = D.time_splits(100, (0.55, 0.15, 0.30), gap=5)
    ranges, gaps = split_time_ranges({"times": times, "split_ranges": s}, 10)
    assert all(g > 0 for g in gaps.values())
    bad = dict(s)
    bad["val"] = s["train"].copy()
    bad["val"][40:60] = True
    with pytest.raises(AssertionError):
        split_time_ranges({"times": times, "split_ranges": bad}, 10)


def test_mask_suspends_hides_sleep_gap():
    from traceguard.data.dataset import mask_suspends

    times = np.arange(0, 1000, 10)
    present = np.ones(len(times), dtype=bool)
    out = mask_suspends(times, present, [{"at": 200, "lost_s": 300}], settle_s=60)
    assert out[times < 190].all() and out[times > 560].all()
    assert not out[(times >= 200) & (times <= 560)].any()
    assert present.all()  # input untouched
