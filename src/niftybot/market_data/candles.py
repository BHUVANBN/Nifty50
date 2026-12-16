"""Tick → candle builder (1m and 5m) and stale-feed detection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd

from niftybot.broker.base import Tick


@dataclass
class Bar:
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


class CandleBuilder:
    def __init__(self, minutes: int):
        self.minutes = minutes
        self.cur: dict[str, Bar] = {}
        self.done: dict[str, list[Bar]] = {}

    def _bucket(self, ts: datetime) -> datetime:
        m = (ts.hour * 60 + ts.minute) // self.minutes * self.minutes
        return ts.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)

    def on_tick(self, t: Tick) -> Bar | None:
        b0 = self._bucket(t.ts)
        bar = self.cur.get(t.symbol)
        closed = None
        if bar is not None and bar.start != b0:
            self.done.setdefault(t.symbol, []).append(bar)
            closed, bar = bar, None
        if bar is None:
            self.cur[t.symbol] = Bar(b0, t.ltp, t.ltp, t.ltp, t.ltp, t.volume)
        else:
            bar.high = max(bar.high, t.ltp)
            bar.low = min(bar.low, t.ltp)
            bar.close = t.ltp
            bar.volume += t.volume
        return closed

    def frame(self, symbol: str) -> pd.DataFrame:
        bars = self.done.get(symbol, [])
        return pd.DataFrame([b.__dict__ for b in bars]).set_index("start") if bars else \
            pd.DataFrame(columns=["open", "high", "low", "close", "volume"])


class StaleFeed:
    def __init__(self, max_gap_sec: float):
        self.max_gap = timedelta(seconds=max_gap_sec)
        self.last: datetime | None = None
        self.stale = False

    def on_tick(self, ts: datetime) -> None:
        self.last = ts
        self.stale = False

    def check(self, now: datetime) -> bool:
        """True exactly when the feed turns stale (alert once)."""
        if self.last is None or self.stale:
            return False
        if now - self.last >= self.max_gap:
            self.stale = True
            return True
        return False
