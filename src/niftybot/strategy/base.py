"""Strategy plug-in interface. Strategies only propose Signals; the risk engine
decides, and execution places orders."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

import pandas as pd


@dataclass
class Signal:
    strategy: str            # e.g. "trend_orb"
    instrument: str          # broker symbol
    side: Literal["BUY", "SELL"]
    entry: float             # limit price
    stop: float
    target: float
    p_win: float             # strategy's estimate; risk engine uses the shrunk rate
    reason: str              # one line for the alert
    product: Literal["INTRADAY", "DELIVERY"]
    sleeve: str              # e.g. "t1_etf_swing", "t3_options"
    # execution hints (optional)
    partial_at_r: float | None = None    # take half at this R, trail the rest
    trail_dist: float | None = None      # trailing distance in price points
    note: str = ""                       # e.g. "P(trend) 0.68"

    @property
    def risk_points(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def reward_points(self) -> float:
        return abs(self.target - self.entry)


@dataclass
class MarketContext:
    now: datetime
    bars: dict[str, pd.DataFrame] = field(default_factory=dict)   # symbol -> OHLCV
    extra: dict[str, Any] = field(default_factory=dict)


class Strategy(Protocol):
    name: str
    timeframe: str           # "5m" intraday or "1d" swing
    min_tier: int            # lowest tier allowed to trade it live

    def on_bar(self, ctx: MarketContext) -> Signal | list[Signal] | None: ...
