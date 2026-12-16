"""Performance metrics: expectancy, Sharpe, drawdown, deflated Sharpe, Monte Carlo drawdown."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd
from scipy.stats import norm  # scipy ships with scikit-learn

EULER = 0.5772156649


@dataclass
class Metrics:
    start: str
    end: str
    trades: int
    win_rate: float
    expectancy_rs: float
    avg_r: float
    net_pnl: float
    total_return: float
    cagr: float
    sharpe: float
    max_drawdown: float
    deflated_sharpe_prob: float
    deflated_sharpe_excess: float
    mc_dd_p95: float
    benchmark_return: float | None = None
    n_trials: int = 1

    def as_dict(self) -> dict:
        return asdict(self)


def max_drawdown(equity: pd.Series) -> float:
    if equity.empty:
        return 0.0
    peak = equity.cummax()
    return float(((peak - equity) / peak).max())


def sharpe(daily_ret: pd.Series, rf: float = 0.0) -> float:
    r = daily_ret.dropna() - rf / 252
    sd = r.std()
    return float(r.mean() / sd * math.sqrt(252)) if sd and sd > 1e-9 else 0.0


def deflated_sharpe(daily_ret: pd.Series, n_trials: int, trial_sr_std: float | None = None,
                    rf: float = 0.0) -> tuple[float, float]:
    """Bailey & López de Prado (2014). Returns (probability the true SR > the
    expected max SR of n_trials noise strategies, annualised SR − SR0)."""
    r = daily_ret.dropna() - rf / 252
    t = len(r)
    if t < 30 or r.std() <= 1e-9:
        return 0.0, 0.0
    sr = r.mean() / r.std()                        # per-period
    skew = float(((r - r.mean()) ** 3).mean() / r.std() ** 3)
    kurt = float(((r - r.mean()) ** 4).mean() / r.std() ** 4)
    sd = trial_sr_std if trial_sr_std is not None else 1 / math.sqrt(t)
    n = max(1, n_trials)
    sr0 = 0.0 if n == 1 else sd * ((1 - EULER) * norm.ppf(1 - 1 / n)
                                   + EULER * norm.ppf(1 - 1 / (n * math.e)))
    denom = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr**2))
    z = (sr - sr0) * math.sqrt(t - 1) / denom
    return float(norm.cdf(z)), float((sr - sr0) * math.sqrt(252))


def mc_drawdown(trade_pnls: list[float], capital: float, paths: int = 10_000,
                q: float = 0.95, seed: int = 0) -> float:
    """95th-percentile max drawdown over random reorderings of the trade sequence."""
    p = np.asarray(trade_pnls, float)
    if p.size == 0 or capital <= 0:
        return 0.0
    rng = np.random.default_rng(seed)
    idx = np.argsort(rng.random((paths, p.size)), axis=1)
    eq = capital + np.cumsum(p[idx], axis=1)
    eq = np.concatenate([np.full((paths, 1), capital), eq], axis=1)
    peak = np.maximum.accumulate(eq, axis=1)
    dd = ((peak - eq) / peak).max(axis=1)
    return float(np.quantile(dd, q))


def compute(equity: pd.Series, trades: pd.DataFrame, capital: float, n_trials: int = 1,
            rf: float = 0.0, mc_paths: int = 10_000,
            benchmark: pd.Series | None = None) -> Metrics:
    ret = equity.pct_change().dropna()
    years = max(1e-9, (equity.index[-1] - equity.index[0]).days / 365.25) if len(equity) else 1
    total = float(equity.iloc[-1] / equity.iloc[0] - 1) if len(equity) else 0.0
    n = len(trades)
    net = trades["net_pnl"].astype(float) if n else pd.Series(dtype=float)
    dsr_p, dsr_x = deflated_sharpe(ret, n_trials, rf=rf)
    bench = None
    if benchmark is not None and len(benchmark) > 1:
        b = benchmark.reindex(equity.index).ffill().dropna()
        bench = float(b.iloc[-1] / b.iloc[0] - 1) if len(b) > 1 else None
    return Metrics(
        start=str(equity.index[0].date()) if len(equity) else "",
        end=str(equity.index[-1].date()) if len(equity) else "",
        trades=n,
        win_rate=float((net > 0).mean()) if n else 0.0,
        expectancy_rs=float(net.mean()) if n else 0.0,
        avg_r=float(trades["r_multiple"].astype(float).mean()) if n else 0.0,
        net_pnl=float(net.sum()) if n else 0.0,
        total_return=total,
        cagr=float((1 + total) ** (1 / years) - 1) if total > -1 else -1.0,
        sharpe=sharpe(ret, rf),
        max_drawdown=max_drawdown(equity),
        deflated_sharpe_prob=dsr_p,
        deflated_sharpe_excess=dsr_x,
        mc_dd_p95=mc_drawdown(list(net), capital, mc_paths),
        benchmark_return=bench,
        n_trials=n_trials,
    )
