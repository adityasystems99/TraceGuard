"""build_tensor edge cases (the live KeyError(0) / IndexError) and proof that normal windows
give exactly the same output as the original implementation."""

import numpy as np
import pandas as pd

from traceguard.collect.consumer import windows_to_rows
from traceguard.collect.windows import summarize
from traceguard.data.dataset import FEATURES, SERVICES, build_tensor
from traceguard.serve.predictor import window_to_row


def build_tensor_original(df: pd.DataFrame, window_s: int = 10):
    """Verbatim copy of build_tensor before the fix (git 16caba7), used as the reference."""
    t0, t1 = int(df.window_start.min()), int(df.window_start.max())
    times = np.arange(t0, t1 + window_s, window_s)
    tindex = {t: i for i, t in enumerate(times)}
    sindex = {s: i for i, s in enumerate(SERVICES)}
    T, N, F = len(times), len(SERVICES), len(FEATURES)
    X = np.zeros((T, N, F), dtype=np.float32)
    present = np.zeros(T, dtype=bool)
    present[[tindex[t] for t in df.window_start.unique()]] = True
    fi = {f: i for i, f in enumerate(FEATURES)}

    svc = df[(df.kind == "svc") & df.name.isin(SERVICES)]
    ti = svc.window_start.map(tindex).to_numpy()
    si = svc.name.map(sindex).to_numpy()
    for col, feat in (("count", "srv_count"), ("error_rate", "srv_err"), ("p50_ms", "srv_p50"),
                      ("p95_ms", "srv_p95"), ("p99_ms", "srv_p99")):
        X[ti, si, fi[feat]] = svc[col].to_numpy()

    edges = df[df.kind == "edge"].copy()
    parts = edges.name.str.split("->", expand=True)
    edges["src"], edges["dst"] = parts[0], parts[1]
    edges = edges[edges.src.isin(SERVICES) & edges.dst.isin(SERVICES)]
    edge_counts = np.zeros((N, N), dtype=np.float64)
    for (src, dst), g in edges.groupby(["src", "dst"]):
        edge_counts[sindex[src], sindex[dst]] = g["count"].sum()

    for key, prefix in (("dst", "in"), ("src", "out")):
        g = edges.assign(err_n=edges["errors"], w_p50=edges["p50_ms"] * edges["count"])
        agg = g.groupby(["window_start", key]).agg(
            count=("count", "sum"), err_n=("err_n", "sum"), w_p50=("w_p50", "sum"),
            p95=("p95_ms", "max")).reset_index()
        ti = agg.window_start.map(tindex).to_numpy()
        si = agg[key].map(sindex).to_numpy()
        cnt = agg["count"].to_numpy()
        safe = np.maximum(cnt, 1)
        X[ti, si, fi[f"{prefix}_count"]] = cnt
        X[ti, si, fi[f"{prefix}_err"]] = agg["err_n"].to_numpy() / safe
        X[ti, si, fi[f"{prefix}_p95"]] = agg["p95"].to_numpy()
        if prefix == "in":
            X[ti, si, fi["in_p50"]] = agg["w_p50"].to_numpy() / safe
    return times, X, present, edge_counts


def normal_windows(n=5, seed=0):
    rng = np.random.default_rng(seed)
    out = []
    for t in range(n):
        out.append({
            "window_start": 1_800_000_000 + 10 * t,
            "services": {"frontend": summarize(rng.gamma(9, 10, 80).tolist(), 2),
                         "cartservice": summarize(rng.gamma(4, 1, 30).tolist(), 0),
                         "unknown": summarize([1.0] * 3, 0)},
            "edges": {"frontend->cartservice": summarize(rng.gamma(4, 1, 30).tolist(), 1),
                      "frontend->productcatalogservice": summarize(rng.gamma(4, 2, 60).tolist(), 0),
                      "loadgenerator->frontend": summarize([3.0] * 5, 0),
                      "checkoutservice->paymentservice": summarize(rng.gamma(2, 1, 9).tolist(), 0)},
        })
    return out


def test_normal_windows_identical_to_original():
    df = pd.DataFrame(windows_to_rows(normal_windows()))
    new, old = build_tensor(df), build_tensor_original(df)
    for a, b in zip(new, old, strict=True):
        np.testing.assert_array_equal(a, b)
    # single window (the live path) too
    one = pd.DataFrame(windows_to_rows(normal_windows(1, seed=3)))
    for a, b in zip(build_tensor(one), build_tensor_original(one), strict=True):
        np.testing.assert_array_equal(a, b)


def test_window_without_edges_no_keyerror():
    """The live KeyError(0): SERVER spans only (e.g. kubelet probes), no client calls yet."""
    w = {"window_start": 1000, "services": {"frontend": summarize([50.0] * 20, 0)}, "edges": {}}
    row = window_to_row(w)
    fi = FEATURES.index
    assert row.shape == (len(SERVICES), len(FEATURES))
    assert row[0, fi("srv_count")] == 20 and row[0, fi("srv_p99")] == 50.0
    assert row[:, fi("in_count")].sum() == 0 and row[:, fi("out_count")].sum() == 0


def test_window_with_only_unknown_services_no_indexerror():
    w = {"window_start": 1000, "services": {"unknown": summarize([5.0] * 4, 0)},
         "edges": {"unknown->otherservice": summarize([1.0] * 2, 0)}}
    assert not window_to_row(w).any()


def test_window_with_edges_but_no_known_service():
    w = {"window_start": 1000, "services": {},
         "edges": {"frontend->cartservice": summarize([5.0] * 4, 0)}}
    row = window_to_row(w)
    assert row[SERVICES.index("cartservice"), FEATURES.index("in_count")] == 4
    assert row[0, FEATURES.index("srv_count")] == 0
