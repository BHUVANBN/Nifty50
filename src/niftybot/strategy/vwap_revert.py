"""Range mode — VWAP reversion. z = (price − VWAP) ÷ σ_intraday; fade |z| > 2 only
with VIX below its 20-day mean and price between the largest call and put OI
strikes. Stop at |z| = 3; target VWAP."""

from __future__ import annotations

from niftybot.config import VwapRevert
from niftybot.strategy.base import MarketContext, Signal


class VWAPRevert:
    name = "vwap_revert"
    timeframe = "5m"
    min_tier = 3

    def __init__(self, cfg: VwapRevert, sleeve: str = "t4_futures", min_bars: int = 6):
        self.cfg = cfg
        self.sleeve = sleeve
        self.min_bars = min_bars
        self._last = None

    def on_bar(self, ctx: MarketContext) -> Signal | None:
        x = ctx.extra
        dev = x["dev_series"]            # today's (close − vwap) per bar so far
        if len(dev) < self.min_bars:
            return None
        sigma = float(dev.std())
        if sigma <= 0:
            return None
        close, vwap = x["close"], x["vwap"]
        z = (close - vwap) / sigma
        vix, vix_mean = x.get("vix"), x.get("vix_mean20")
        if vix is not None and vix_mean is not None and vix >= vix_mean:
            return None
        band = x.get("oi_band")
        if band is not None and not (band[0] <= close <= band[1]):
            return None
        if abs(z) <= self.cfg.entry_z or abs(z) >= self.cfg.stop_z:
            return None
        side = "SELL" if z > 0 else "BUY"
        key = (ctx.now.date(), side)
        if self._last == key:
            return None
        self._last = key
        d = 1 if side == "BUY" else -1
        stop = vwap - d * self.cfg.stop_z * sigma
        return Signal(self.name, x["fut_symbol"], side, round(close, 1), round(stop, 1),
                      round(vwap, 1), 0.5, f"VWAP fade z={z:+.2f}", "INTRADAY", self.sleeve,
                      note=f"P(trend) {x.get('p_trend', 0.5):.2f}")
