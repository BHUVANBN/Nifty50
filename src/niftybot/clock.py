"""IST clock and trading-calendar helpers. Injectable so tests control time."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)


class Clock:
    def now(self) -> datetime:
        return datetime.now(IST)

    def monotonic(self) -> float:
        import time as _t
        return _t.monotonic()


class FakeClock(Clock):
    def __init__(self, start: datetime):
        self._now = start if start.tzinfo else start.replace(tzinfo=IST)
        self._mono = 0.0

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)
        self._mono += seconds

    def set(self, dt: datetime) -> None:
        dt = dt if dt.tzinfo else dt.replace(tzinfo=IST)
        self._mono += (dt - self._now).total_seconds()
        self._now = dt


def is_trading_day(d: date, holidays: Iterable[date]) -> bool:
    return d.weekday() < 5 and d not in set(holidays)


def in_market_hours(dt: datetime, holidays: Iterable[date]) -> bool:
    dt = dt.astimezone(IST)
    return is_trading_day(dt.date(), holidays) and MARKET_OPEN <= dt.time() <= MARKET_CLOSE


def iso_week(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"
