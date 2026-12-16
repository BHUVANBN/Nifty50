"""Intraday sleeve: regime at 09:45 picks trend (ORB) or range (VWAP reversion)
mode, or no trades; filters apply to all modes."""

from __future__ import annotations

from niftybot.config import Settings
from niftybot.risk.options_iv import option_levels_from_underlying
from niftybot.strategy.base import MarketContext, Signal
from niftybot.strategy.filters import entry_blocked
from niftybot.strategy.regime import classify
from niftybot.strategy.trend_orb import TrendORB
from niftybot.strategy.vwap_revert import VWAPRevert


class IntradaySleeve:
    name = "intraday"
    timeframe = "5m"
    min_tier = 3

    def __init__(self, settings: Settings, sleeve: str = "t4_futures"):
        self.s = settings
        self.orb = TrendORB(settings.trend_orb, sleeve)
        self.rev = VWAPRevert(settings.vwap_revert, sleeve)
        self.blocked_reasons: dict[str, int] = {}

    def mode(self, p_trend: float) -> str:
        return classify(p_trend, self.s.regime.trend_threshold, self.s.regime.range_threshold)

    def on_bar(self, ctx: MarketContext) -> Signal | None:
        x = ctx.extra
        why = entry_blocked(self.s, ctx.now, x.get("vix_open"), x.get("vix"))
        if why:
            self.blocked_reasons[why] = self.blocked_reasons.get(why, 0) + 1
            return None
        m = x.get("mode", "none")
        if m == "trend":
            return self.orb.on_bar(ctx)
        if m == "range":
            return self.rev.on_bar(ctx)
        return None


def to_option_signal(sig: Signal, option_symbol: str, premium: float, delta: float,
                     sleeve: str = "t3_options") -> Signal:
    """OPT_ITM: map an underlying signal to a one-strike-ITM option buy through delta.
    A short underlying signal becomes a put BUY (never an option sell)."""
    entry, stop, target = option_levels_from_underlying(premium, delta, sig.entry, sig.stop,
                                                        sig.target)
    return Signal(sig.strategy, option_symbol, "BUY", round(entry, 2), round(stop, 2),
                  round(target, 2), sig.p_win, sig.reason + f" via {option_symbol}",
                  "INTRADAY", sleeve, partial_at_r=sig.partial_at_r,
                  trail_dist=(sig.trail_dist * abs(delta)) if sig.trail_dist else None,
                  note=sig.note)
