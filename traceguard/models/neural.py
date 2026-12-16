"""Neural models: LSTM/GRU baselines and the call-graph Transformer (TraceGuard model).

All take x of shape [batch, L (time), N (services), F (features)] and return one logit.
"""

from __future__ import annotations

import torch
from torch import nn


class RNNClassifier(nn.Module):
    """LSTM or GRU over time. Each time step sees all services' features flattened."""

    def __init__(self, n_services: int, n_features: int, hidden: int = 64, cell: str = "lstm",
                 dropout: float = 0.2):
        super().__init__()
        rnn = nn.LSTM if cell == "lstm" else nn.GRU
        self.inp = nn.Linear(n_services * n_features, hidden)
        self.rnn = rnn(hidden, hidden, num_layers=1, batch_first=True)
        self.head = nn.Sequential(nn.Dropout(dropout), nn.Linear(hidden, 1))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        b, length = x.shape[:2]
        h = torch.relu(self.inp(x.reshape(b, length, -1)))
        out, _ = self.rnn(h)
        return self.head(out[:, -1]).squeeze(-1)


def graph_attention_mask(adj: torch.Tensor) -> torch.Tensor:
    """Boolean mask for nn.MultiheadAttention (True = NOT allowed to attend).

    A service may attend to itself, to services it calls and to services that call it."""
    n = adj.shape[0]
    allowed = (adj > 0) | (adj.T > 0) | torch.eye(n, dtype=torch.bool, device=adj.device)
    return ~allowed


class SpatioTemporalBlock(nn.Module):
    """One layer: attention across services (per time step), then across time (per service)."""

    def __init__(self, d: int, heads: int, dropout: float):
        super().__init__()
        self.spatial = nn.MultiheadAttention(d, heads, dropout=dropout, batch_first=True)
        self.temporal = nn.MultiheadAttention(d, heads, dropout=dropout, batch_first=True)
        self.n1, self.n2, self.n3 = nn.LayerNorm(d), nn.LayerNorm(d), nn.LayerNorm(d)
        self.ff = nn.Sequential(nn.Linear(d, 2 * d), nn.GELU(), nn.Dropout(dropout),
                                nn.Linear(2 * d, d))
        self.drop = nn.Dropout(dropout)

    def forward(self, h: torch.Tensor, space_mask: torch.Tensor | None) -> torch.Tensor:
        b, length, n, d = h.shape
        s = self.n1(h).reshape(b * length, n, d)                       # services as tokens
        a, _ = self.spatial(s, s, s, attn_mask=space_mask, need_weights=False)
        h = h + self.drop(a.reshape(b, length, n, d))
        t = self.n2(h).permute(0, 2, 1, 3).reshape(b * n, length, d)   # time steps as tokens
        a, _ = self.temporal(t, t, t, need_weights=False)
        h = h + self.drop(a.reshape(b, n, length, d).permute(0, 2, 1, 3))
        return h + self.drop(self.ff(self.n3(h)))


class CallGraphTransformer(nn.Module):
    """Spatio-temporal Transformer whose service-to-service attention follows the call graph.

    use_graph=False gives the 'no call-graph attention' ablation (every service attends to
    every other service). The same encoder supports masked-feature pre-training via
    `reconstruct`, and failure classification via `forward`."""

    def __init__(self, n_services: int, n_features: int, lookback: int, adj: torch.Tensor,
                 d: int = 32, heads: int = 4, layers: int = 2, dropout: float = 0.1,
                 use_graph: bool = True):
        super().__init__()
        self.inp = nn.Linear(n_features, d)
        self.service_emb = nn.Parameter(torch.randn(n_services, d) * 0.02)
        self.time_emb = nn.Parameter(torch.randn(lookback, d) * 0.02)
        self.mask_token = nn.Parameter(torch.zeros(d))
        self.blocks = nn.ModuleList(SpatioTemporalBlock(d, heads, dropout) for _ in range(layers))
        self.norm = nn.LayerNorm(d)
        self.recon_head = nn.Linear(d, n_features)
        self.cls_head = nn.Sequential(nn.Linear(2 * d, d), nn.GELU(), nn.Dropout(dropout),
                                      nn.Linear(d, 1))
        # time-to-failure head: minutes until the next SLO breach (trained only on windows
        # that have one within a few minutes)
        self.ttf_head = nn.Sequential(nn.Linear(2 * d, d), nn.GELU(), nn.Linear(d, 1))
        self.use_graph = use_graph
        self.register_buffer("space_mask", graph_attention_mask(adj))

    def encode(self, x: torch.Tensor, token_mask: torch.Tensor | None = None) -> torch.Tensor:
        h = self.inp(x)
        if token_mask is not None:  # [B, L, N] True = hidden from the model
            h = torch.where(token_mask[..., None], self.mask_token.expand_as(h), h)
        h = h + self.service_emb[None, None] + self.time_emb[None, :, None]
        mask = self.space_mask if self.use_graph else None
        for blk in self.blocks:
            h = blk(h, mask)
        return self.norm(h)

    def reconstruct(self, x: torch.Tensor, token_mask: torch.Tensor) -> torch.Tensor:
        return self.recon_head(self.encode(x, token_mask))

    def _pooled(self, x: torch.Tensor) -> torch.Tensor:
        h = self.encode(x)[:, -1]                       # last time step, all services [B, N, d]
        return torch.cat([h.mean(1), h.max(1).values], dim=-1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.cls_head(self._pooled(x)).squeeze(-1)

    def forward_both(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """(failure logit, time-to-failure in minutes)"""
        pooled = self._pooled(x)
        return self.cls_head(pooled).squeeze(-1), self.ttf_head(pooled).squeeze(-1)


def n_params(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters() if p.requires_grad)
