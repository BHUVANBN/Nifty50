"""T1 ETF trend swing (daily bars, run at 15:20).

1. Regime: trade only while the regime index closes above its 200-day average.
2. Entry: close above the prior 20-day high and above the 50-day EMA.
3. Stop 2 × ATR(14) below entry; trail at 3 × ATR; exit on a close below the 50-day EMA.
4. Sizing by the risk engine (1% per position, ≤ 4 positions).
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from niftybot.config import Swing
from niftybot.market_data.indicators import atr, ema, prior_high, sma
from niftybot.strategy.base import MarketContext, Signal


@dataclass
class Action:
    kind: str          # move_stop | exit
    symbol: str
    price: float = 0.0
    reason: str = ""


class SwingETF:
    name = "swing_etf"
    timeframe = "1d"
    min_tier = 1
    sleeve = "t1_etf_swing"

    def __init__(self, cfg: Swing, universe: list[str] | None = None):
        self.cfg = cfg
        self.universe = [s for s in (universe or cfg.universe_etfs) if s != cfg.safe_haven]

    def regime_on(self, ctx: MarketContext) -> bool:
        idx = ctx.bars.get(self.cfg.regime_index)
        if idx is None or len(idx) < self.cfg.regime_sma_days:
            return False
        m = sma(idx["close"], self.cfg.regime_sma_days).iloc[-1]
        return bool(idx["close"].iloc[-1] > m)

    def _levels(self, df: pd.DataFrame) -> tuple[float, float, float, float] | None:
        c = self.cfg
        if len(df) < max(c.ema_days, c.breakout_days, c.atr_days) + 2:
            return None
        close = float(df["close"].iloc[-1])
        ph = float(prior_high(df["high"], c.breakout_days).iloc[-1])
        e = float(ema(df["close"], c.ema_days).iloc[-1])
        a = float(atr(df, c.atr_days).iloc[-1])
        return close, ph, e, a

    def eligible(self, ctx: MarketContext) -> list[str]:
        return self.universe

    def on_bar(self, ctx: MarketContext) -> list[Signal]:
        if not self.regime_on(ctx):
            return []
        held = set(ctx.extra.get("held", ()))
        out = []
        for sym in self.eligible(ctx):
            if sym in held or sym not in ctx.bars:
                continue
            lv = self._levels(ctx.bars[sym])
            if lv is None:
                continue
            close, ph, e, a = lv
            if close > ph and close > e and a > 0:
                stop = close - self.cfg.stop_atr_mult * a
                target = close + self.cfg.target_r * (close - stop)
                out.append(Signal(self.name, sym, "BUY", round(close, 2), round(stop, 2),
                                  round(target, 2), self.cfg.default_p_win,
                                  f"close {close:.2f} > 20d high {ph:.2f} and EMA50 {e:.2f}",
                                  "DELIVERY", self.sleeve))
        return out

    def manage(self, ctx: MarketContext, held: dict[str, float]) -> list[Action]:
        """held: symbol -> current stop. Exit below EMA50, else trail 3 × ATR."""
        acts = []
        for sym, cur_stop in held.items():
            df = ctx.bars.get(sym)
            if df is None:
                continue
            lv = self._levels(df)
            if lv is None:
                continue
            close, _, e, a = lv
            if close < e:
                acts.append(Action("exit", sym, reason="ema_exit"))
                continue
            trail = round(close - self.cfg.trail_atr_mult * a, 2)
            if trail > cur_stop:
                acts.append(Action("move_stop", sym, trail))
        return acts
