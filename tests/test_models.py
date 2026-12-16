import numpy as np
import torch

from traceguard.models.baselines import IForestModel, max_zscore_score, window_features
from traceguard.models.neural import CallGraphTransformer, RNNClassifier, graph_attention_mask
from traceguard.models.train import (
    choose_epochs,
    dev_folds,
    finetune,
    make_windows,
    pretrain,
    scorable_index,
    signal_free_positives,
)

N, F, L = 4, 3, 5


def adj():
    a = torch.zeros(N, N)
    a[0, 1] = a[1, 2] = 1  # 0 calls 1, 1 calls 2; 3 is isolated
    return a


def test_graph_mask_allows_neighbours_both_ways_and_self():
    m = graph_attention_mask(adj())
    assert not m[0, 1] and not m[1, 0] and not m[1, 2] and not m[3, 3]
    assert m[0, 2] and m[0, 3]  # not directly connected -> blocked


def test_transformer_shapes_and_graph_ablation():
    x = torch.randn(2, L, N, F)
    for use_graph in (True, False):
        m = CallGraphTransformer(N, F, L, adj(), d=8, heads=2, layers=1, use_graph=use_graph)
        assert m(x).shape == (2,)
        tm = torch.zeros(2, L, N, dtype=torch.bool)
        tm[:, -1, 0] = True
        assert m.reconstruct(x, tm).shape == x.shape


def test_isolated_service_is_unaffected_by_others_under_graph_mask():
    torch.manual_seed(0)
    m = CallGraphTransformer(N, F, L, adj(), d=8, heads=2, layers=1, dropout=0.0).eval()
    x = torch.randn(1, L, N, F)
    x2 = x.clone()
    x2[:, :, 0] += 5.0  # change service 0 only
    h1, h2 = m.encode(x), m.encode(x2)
    assert torch.allclose(h1[0, :, 3], h2[0, :, 3], atol=1e-5)  # service 3 never sees 0


def test_rnn_shapes():
    for cell in ("lstm", "gru"):
        assert RNNClassifier(N, F, hidden=8, cell=cell)(torch.randn(3, L, N, F)).shape == (3,)


def test_pretrain_and_finetune_run():
    rng = np.random.default_rng(0)
    Xw = rng.normal(size=(40, L, N, F)).astype(np.float32)
    y = (Xw[:, -1, 0, 0] > 0).astype(np.int64)
    m = CallGraphTransformer(N, F, L, adj(), d=8, heads=2, layers=1)
    losses = pretrain(m, Xw, epochs=2, seed=0, log=lambda s: None)
    assert len(losses) == 2 and all(np.isfinite(losses))
    out = finetune(m, Xw, y, epochs=3, seed=0, log=lambda s: None, evals={"va": (Xw, y)})
    assert len(out["curves"]["va"]) == 3 and len(out["preds"]["va"]) == 3
    assert out["preds"]["va"][-1].shape == (40,)


def test_learning_signal_is_learned():
    """A clearly learnable rule must reach high PR-AUC (guards against broken training loops)."""
    torch.manual_seed(0)
    rng = np.random.default_rng(1)
    Xw = rng.normal(size=(400, L, N, F)).astype(np.float32)
    y = (Xw[:, -2:, 1, 0].mean(1) > 0.8).astype(np.int64)
    m = RNNClassifier(N, F, hidden=16, cell="gru")
    out = finetune(m, Xw[:300], y[:300], epochs=15, seed=0, log=lambda s: None,
                   evals={"va": (Xw[300:], y[300:])}, noise=0.0, token_drop=0.0)
    assert max(out["curves"]["va"]) > 0.8


def test_dev_folds_are_forward_chaining_with_gap():
    dev = np.arange(100, 600)
    folds = list(dev_folds(dev, gap=24))
    assert len(folds) == 3
    for tr, va in folds:
        assert tr.max() < va.min() - 24  # train strictly in the past, with a gap
    oof = np.concatenate([va for _, va in folds])
    assert np.array_equal(oof, np.concatenate(np.array_split(dev, 5)[2:]))  # last 3/5 of dev


def test_dev_folds_balance_positives_and_stay_forward():
    dev = np.arange(0, 1000)
    y = np.zeros(1000, int)
    y[50:60] = y[100:110] = y[150:160] = y[200:210] = y[900:910] = 1  # bursty, late gap
    folds = list(dev_folds(dev, gap=10, y=y))
    for tr, va in folds:
        assert tr.max() < va.min() - 10 and y[va].sum() > 0 and y[tr].sum() > 0


def test_signal_free_positives_only_before_fault_start():
    T, W = 40, 10
    times = np.arange(T) * W
    failing = np.zeros(T, bool)
    failing[20:24] = True
    y = np.zeros(T, int)
    y[14:20] = 1  # horizon 6 before the incident
    ep_idx = np.full(T, -1)
    ep_idx[18:30] = 0  # fault active from window 18
    ds = {"y": y, "failing": failing, "ep_idx": ep_idx, "times": times,
          "config": {"horizon": 6, "window_s": W}, "episodes": [{"start": 185.0}]}
    sf = signal_free_positives(ds)
    # windows 14..17 end (t*10+10) <= 185 -> signal-free; window 18 overlaps the fault start
    assert sf.tolist()[14:20] == [True, True, True, True, False, False]
    assert not sf[:14].any()


def test_choose_epochs_uses_smoothed_mean():
    curves = [[0.1, 0.5, 0.2, 0.6, 0.6, 0.6], [0.1, 0.5, 0.2, 0.6, 0.6, 0.6]]
    ep, mean = choose_epochs(curves)
    assert ep in (4, 5, 6) and len(mean) == 6  # the lone spike at epoch 2 loses after smoothing


def test_scorable_index_and_windows():
    present = np.array([1, 1, 1, 0, 1, 1, 1, 1], dtype=bool)
    idx = scorable_index(present, 3)
    assert idx.tolist() == [2, 6, 7]
    X = np.arange(8)[:, None, None].repeat(N, 1).repeat(F, 2).astype(np.float32)
    w = make_windows(X, idx, 3)
    assert w.shape == (3, 3, N, F) and w[1, :, 0, 0].tolist() == [4, 5, 6]


def test_baseline_scores():
    X = np.zeros((10, 10, 12), dtype=np.float32)
    X[5, 2, 3] = 7.0  # some service's srv_p95 z-score
    assert max_zscore_score(X)[5] == 7.0
    idx = np.arange(3, 10)
    assert window_features(X, idx).shape[0] == len(idx)
    m = IForestModel(seed=0).fit(X + np.random.default_rng(0).normal(0, 0.1, X.shape), idx)
    assert m.score(X, idx).shape == (len(idx),)
