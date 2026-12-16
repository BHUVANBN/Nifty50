"""Portfolio VaR / expected shortfall by bootstrap of joint daily returns."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class VarResult:
    var95: float      # loss as a positive fraction of capital
    es95: float


def portfolio_var(daily_returns: np.ndarray, exposures: np.ndarray, capital: float,
                  horizon_days: int = 1, paths: int = 10_000, seed: int = 0) -> VarResult:
    """daily_returns: (days, assets) joint history; exposures: rupee value per asset
    (negative for shorts). Resamples whole days to keep cross-correlation."""
    r = np.asarray(daily_returns, float)
    e = np.asarray(exposures, float)
    if r.size == 0 or capital <= 0 or not np.any(e):
        return VarResult(0.0, 0.0)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, r.shape[0], size=(paths, horizon_days))
    growth = np.prod(1 + r[idx], axis=1)            # (paths, assets)
    pnl = (growth - 1) @ e
    losses = -pnl / capital
    var = float(np.quantile(losses, 0.95))
    tail = losses[losses >= var]
    return VarResult(max(0.0, var), max(0.0, float(tail.mean()) if tail.size else var))
