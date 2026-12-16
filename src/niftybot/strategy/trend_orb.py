"""Trend mode — opening-range breakout.

Enter when a 5-minute bar closes beyond the opening-range high/low by
k × σ(5-minute returns), on the same side of VWAP, with breadth agreeing.
Stop at the closer of the range midpoint and VWAP. Take half at 1.5R and trail the
rest by 2 × ATR(5-minute); the signal's target is that first take-profit.
"""

from __future__ import annotations

from niftybot.config import TrendOrb
from niftybot.strategy.base import MarketContext, Signal


class TrendORB:
    name = "trend_orb"
    timeframe = "5m"
    min_tier = 3

    def __init__(self, cfg: TrendOrb, sleeve: str = "t4_futures"):
        self.cfg = cfg
        self.sleeve = sleeve
        self._done_day = None

    def on_bar(self, ctx: MarketContext) -> Signal | None:
        x = ctx.extra
        if self._done_day == ctx.now.date():
            return None
        orh, orl = x["or"]
        close, vwap, sigma, atr5 = x["close"], x["vwap"], x["sigma5"], x["atr5"]
        breadth = x.get("breadth")
        band = self.cfg.breakout_k * sigma * close
        side = None
        if close > orh + band and close > vwap and (breadth is None or breadth > 0):
            side = "BUY"
        elif close < orl - band and close < vwap and (breadth is None or breadth < 0):
            side = "SELL"
        if side is None:
            return None
        mid = (orh + orl) / 2
        if side == "BUY":
            cands = [v for v in (mid, vwap) if v < close]
            if not cands:
                return None
            stop = max(cands)
        else:
            cands = [v for v in (mid, vwap) if v > close]
            if not cands:
                return None
            stop = min(cands)
        r = abs(close - stop)
        if r <= 0:
            return None
        d = 1 if side == "BUY" else -1
        target = close + d * self.cfg.partial_at_r * r
        self._done_day = ctx.now.date()
        return Signal(self.name, x["fut_symbol"], side, round(close, 1), round(stop, 1),
                      round(target, 1), 0.5,
                      f"ORB {side} beyond {orh if d > 0 else orl:.1f} by {band:.1f}",
                      "INTRADAY", self.sleeve, partial_at_r=self.cfg.partial_at_r,
                      trail_dist=self.cfg.trail_atr_mult * atr5,
                      note=f"P(trend) {x.get('p_trend', 0.5):.2f}")
