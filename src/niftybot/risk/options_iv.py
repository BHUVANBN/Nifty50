"""Black-Scholes pricing, implied volatility and option-buy filters
(Nifty options are European-style)."""

from __future__ import annotations

import math

import numpy as np


def _n(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(spot: float, strike: float, t: float, r: float, sigma: float, call: bool) -> float:
    if t <= 0 or sigma <= 0:
        return max(0.0, (spot - strike) if call else (strike - spot))
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma**2) * t) / (sigma * math.sqrt(t))
    d2 = d1 - sigma * math.sqrt(t)
    if call:
        return spot * _n(d1) - strike * math.exp(-r * t) * _n(d2)
    return strike * math.exp(-r * t) * _n(-d2) - spot * _n(-d1)


def bs_delta(spot: float, strike: float, t: float, r: float, sigma: float, call: bool) -> float:
    if t <= 0 or sigma <= 0:
        itm = spot > strike if call else spot < strike
        return (1.0 if itm else 0.0) * (1 if call else -1)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma**2) * t) / (sigma * math.sqrt(t))
    return _n(d1) if call else _n(d1) - 1


def implied_vol(price: float, spot: float, strike: float, t: float, r: float,
                call: bool, lo: float = 1e-4, hi: float = 5.0) -> float | None:
    intrinsic = max(0.0, (spot - strike) if call else (strike - spot))
    if price < intrinsic - 1e-9 or t <= 0:
        return None
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if bs_price(spot, strike, t, r, mid, call) > price:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-7:
            break
    return 0.5 * (lo + hi)


def iv_percentile(iv: float, history: list[float] | np.ndarray) -> float:
    """Position of iv within its 1-year range (0 = low, 1 = high)."""
    h = np.asarray(history, float)
    if h.size == 0:
        return 0.5
    lo, hi = float(h.min()), float(h.max())
    return 0.5 if hi <= lo else (iv - lo) / (hi - lo)


def option_buy_allowed(bid: float, ask: float, iv: float | None, iv_history,
                       max_spread_pct: float, iv_skip_pct: float) -> tuple[bool, str]:
    mid = 0.5 * (bid + ask)
    if mid <= 0 or (ask - bid) / mid > max_spread_pct:
        return False, f"spread {(ask - bid) / mid if mid > 0 else 1:.2%} > {max_spread_pct:.2%}"
    if iv is None:
        return False, "IV not computable"
    if iv_percentile(iv, iv_history) >= iv_skip_pct:
        return False, "IV in top 20% of 1-year range"
    return True, ""


def option_levels_from_underlying(premium: float, delta: float, u_entry: float,
                                  u_stop: float, u_target: float) -> tuple[float, float, float]:
    """Map underlying entry/stop/target to option premium levels through delta."""
    d = abs(delta)
    stop = premium - d * abs(u_entry - u_stop)
    target = premium + d * abs(u_target - u_entry)
    return premium, max(stop, 0.05), target
