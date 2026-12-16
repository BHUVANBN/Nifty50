"""T2 stock momentum swing: the T1 rules on liquid Nifty 100 stocks that rank in
the top N by 6- and 12-month volatility-adjusted momentum; skips stocks with
results due within the blackout window."""

from __future__ import annotations

from datetime import timedelta

import numpy as np

from niftybot.config import Swing
from niftybot.market_data.indicators import vol_adjusted_momentum
from niftybot.strategy.base import MarketContext
from niftybot.strategy.swing_etf import SwingETF


class SwingStock(SwingETF):
    name = "swing_stock"
    min_tier = 2
    sleeve = "t2_stock_swing"

    def __init__(self, cfg: Swing, universe: list[str]):
        super().__init__(cfg, universe)

    def eligible(self, ctx: MarketContext) -> list[str]:
        scores = {}
        for sym in self.universe:
            df = ctx.bars.get(sym)
            if df is None:
                continue
            m6 = vol_adjusted_momentum(df["close"], 6)
            m12 = vol_adjusted_momentum(df["close"], 12)
            if np.isfinite(m6) and np.isfinite(m12):
                scores[sym] = (m6 + m12) / 2
        top = sorted(scores, key=scores.get, reverse=True)[: self.cfg.momentum_top_n]
        results = ctx.extra.get("results_dates", {})
        today = ctx.now.date()
        horizon = today + timedelta(days=self.cfg.results_blackout_days)
        return [s for s in top
                if not any(today <= d <= horizon for d in results.get(s, ()))]
