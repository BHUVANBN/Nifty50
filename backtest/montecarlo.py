"""Monte Carlo reshuffle of trades (robustness gate): the 95th-percentile drawdown
must stay under 25%; live loss limits and tier thresholds scale by
(MC drawdown ÷ backtest drawdown) whenever that ratio exceeds 1."""

from __future__ import annotations

from backtest.metrics import mc_drawdown


def limit_scale(mc_dd_p95: float, backtest_dd: float) -> float:
    if backtest_dd <= 0:
        return 1.0
    return max(1.0, mc_dd_p95 / backtest_dd)


def robustness_passes(mc_dd_p95: float, dsr_excess: float, plateau: bool) -> bool:
    return mc_dd_p95 < 0.25 and dsr_excess > 0 and plateau


__all__ = ["mc_drawdown", "limit_scale", "robustness_passes"]
