"""SYNTHETIC data for pipeline tests and demos only. Results on it say nothing
about real edge; reports built from it are stamped SYNTHETIC."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from niftybot.clock import IST


def _bdays(start: date, end: date) -> pd.DatetimeIndex:
    d = pd.bdate_range(start, end)
    return pd.DatetimeIndex([datetime.combine(x.date(), time(15, 30), IST) for x in d])


def _ohlc_from_close(close: np.ndarray, rng, vol: float) -> pd.DataFrame:
    prev = np.concatenate([[close[0]], close[:-1]])
    open_ = prev * (1 + rng.normal(0, vol * 0.3, close.size))
    hi = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, vol * 0.5, close.size)))
    lo = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, vol * 0.5, close.size)))
    return pd.DataFrame({"open": open_, "high": hi, "low": lo, "close": close,
                         "volume": rng.integers(1e5, 1e6, close.size).astype(float)})


def daily_etfs(start: date, end: date, seed: int = 7) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    idx = _bdays(start, end)
    n = len(idx)
    # regime-switching market factor: bull drift / bear drift, persistent states
    state = np.zeros(n, int)
    for i in range(1, n):
        state[i] = state[i - 1] if rng.random() > 1 / 120 else 1 - state[i - 1]
    drift = np.where(state == 0, 0.0007, -0.0008)
    mkt = drift + rng.normal(0, 0.010, n)
    out = {}
    specs = {"NIFTYBEES": (1.0, 0.000, 0.004, 80.0), "BANKBEES": (1.25, 0.0001, 0.008, 180.0),
             "GOLDBEES": (0.05, 0.0003, 0.009, 25.0)}
    for sym, (beta, alpha, idio, p0) in specs.items():
        r = alpha + beta * mkt + rng.normal(0, idio, n)
        close = p0 * np.cumprod(1 + r)
        df = _ohlc_from_close(close, rng, 0.008)
        df.index = idx
        out[sym] = df
    liq = 1000 * np.cumprod(np.full(n, 1 + 0.06 / 252))
    out["LIQUIDBEES"] = pd.DataFrame({"open": liq, "high": liq, "low": liq, "close": liq,
                                      "volume": 1e5}, index=idx)
    return out


def intraday_future(start: date, end: date, seed: int = 11, p_trend: float = 0.3,
                    start_price: float = 18000.0) -> tuple[pd.DataFrame, pd.Series]:
    """5-minute Nifty-future-like bars 09:15–15:25 (75 bars) and a daily VIX series.
    Trend days drift steadily after the opening range; range days mean-revert."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, end)
    rows, idx, vix = [], [], []
    px = start_price
    v = 14.0
    for d in days:
        v = max(9.0, v + rng.normal(0, 0.6) + 0.05 * (14 - v))
        sig = v / 100 / np.sqrt(252 * 75)                 # per-bar vol
        trend = rng.random() < p_trend + 0.02 * (v - 14)
        direction = rng.choice([-1, 1])
        gap = rng.normal(0, 0.004)
        px *= 1 + gap
        anchor = px
        for i in range(75):
            t0 = datetime.combine(d.date(), time(9, 15), IST) + timedelta(minutes=5 * i)
            if trend and i >= 6:
                mu = direction * 2.2 * sig
            elif not trend:
                mu = -0.15 * (px / anchor - 1)
            else:
                mu = 0.0
            r = mu + rng.normal(0, sig)
            o = px
            c = px * (1 + r)
            h = max(o, c) * (1 + abs(rng.normal(0, sig * 0.6)))
            lo = min(o, c) * (1 - abs(rng.normal(0, sig * 0.6)))
            vol = float(rng.integers(2_000, 8_000) * (2 if i < 6 or i > 68 else 1))
            rows.append((o, h, lo, c, vol))
            idx.append(t0)
            px = c
        vix.append((datetime.combine(d.date(), time(15, 30), IST), v))
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"],
                      index=pd.DatetimeIndex(idx))
    vs = pd.Series([x[1] for x in vix], index=pd.DatetimeIndex([x[0] for x in vix]), name="vix")
    return df, vs
