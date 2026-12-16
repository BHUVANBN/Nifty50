"""Indicators on OHLCV DataFrames (index = timestamp, columns open/high/low/close/volume)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift(1)
    return pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(),
                      (df["low"] - prev).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """Wilder's ATR."""
    return true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def prior_high(s: pd.Series, n: int) -> pd.Series:
    """Highest value of the previous n bars (excluding the current bar)."""
    return s.shift(1).rolling(n, min_periods=n).max()


def session_vwap(df: pd.DataFrame) -> pd.Series:
    """VWAP reset each session (use the future's volume; spot has none)."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = df.index.date
    pv = (tp * df["volume"]).groupby(day).cumsum()
    v = df["volume"].groupby(day).cumsum()
    return (pv / v.replace(0, np.nan)).fillna(tp)


def opening_range(day: pd.DataFrame, end_time) -> tuple[float, float] | None:
    """(high, low) of bars that close at or before end_time on one session."""
    bars = day[[t <= end_time for t in (ts.time() for ts in day.index)]]
    if bars.empty:
        return None
    return float(bars["high"].max()), float(bars["low"].min())


def vol_adjusted_momentum(close: pd.Series, months: int) -> float:
    days = 21 * months
    if len(close) <= days:
        return float("nan")
    ret = close.iloc[-1] / close.iloc[-days - 1] - 1
    vol = close.pct_change().iloc[-days:].std() * np.sqrt(252)
    return float(ret / vol) if vol and vol > 0 else float("nan")
