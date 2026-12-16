"""BacktestBroker: the PaperBroker fed by historical bars instead of live ticks,
so backtests run the exact live strategy → risk → execution path.

Each bar is replayed as four ticks — open, then the extreme nearer the open's
direction, the other extreme, close — at increasing times inside the bar.
A signal made on a bar's close can therefore only fill on a later bar."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from niftybot.broker.base import Tick
from niftybot.broker.paper import PaperBroker


def bar_path(o: float, h: float, low: float, c: float, steps: int = 1) -> list[float]:
    """Open → nearer extreme → other extreme → close, with `steps` linear
    sub-steps per leg so stops and limits are crossed rather than jumped."""
    pts = [o, low, h, c] if c >= o else [o, h, low, c]
    if steps <= 1:
        return pts
    out = [pts[0]]
    for a, b in zip(pts, pts[1:], strict=False):
        out += [a + (b - a) * k / steps for k in range(1, steps + 1)]
    return out


class BacktestBroker(PaperBroker):
    def replay_bar(self, symbol: str, start: datetime, duration: timedelta, o: float,
                   h: float, low: float, c: float, volume: float = 0.0,
                   after_tick: Callable[[], None] | None = None, steps: int = 1) -> None:
        path = bar_path(o, h, low, c, steps)
        n = len(path)
        span = duration - timedelta(seconds=2)
        for k, px in enumerate(path):
            ts = start + timedelta(seconds=1) + span * (k / (n - 1))
            self.clock.set(ts)
            self.on_tick(Tick(symbol, ts, px, volume / n))
            if after_tick:
                after_tick()
