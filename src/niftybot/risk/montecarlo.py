"""Pre-trade Monte Carlo: block-bootstrap same-time-of-day 5-minute returns from
the last N sessions up to the square-off bar; estimate who is hit first."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np


@dataclass
class MCResult:
    p_target: float
    p_stop: float
    p_open: float


def signal_seed(*parts) -> int:
    h = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return int.from_bytes(h[:8], "little")


def first_hit(session_returns: np.ndarray, start_bar: int, end_bar: int, entry: float,
              stop: float, target: float, side: str, paths: int = 10_000,
              block: int = 6, seed: int = 0) -> MCResult:
    """session_returns: array (sessions, bars_per_day) of 5-minute simple returns.
    Simulates bars start_bar..end_bar-1 by stitching blocks drawn from random
    sessions at the same time of day."""
    r = np.asarray(session_returns, dtype=float)
    n_sess, _ = r.shape
    horizon = end_bar - start_bar
    if horizon <= 0 or n_sess == 0:
        return MCResult(0.0, 0.0, 1.0)
    rng = np.random.default_rng(seed)
    sim = np.empty((paths, horizon))
    for b0 in range(0, horizon, block):
        b1 = min(b0 + block, horizon)
        pick = rng.integers(0, n_sess, size=paths)
        sim[:, b0:b1] = r[pick, start_bar + b0:start_bar + b1]
    sim = np.nan_to_num(sim)
    price = entry * np.cumprod(1 + sim, axis=1)
    if side == "BUY":
        hit_t, hit_s = price >= target, price <= stop
    else:
        hit_t, hit_s = price <= target, price >= stop
    big = horizon + 1
    t_idx = np.where(hit_t.any(1), hit_t.argmax(1), big)
    s_idx = np.where(hit_s.any(1), hit_s.argmax(1), big)
    tgt = (t_idx < s_idx).mean()
    stp = (s_idx < t_idx).mean()
    # same-bar touches of both count as stop first (conservative)
    both = (t_idx == s_idx) & (t_idx < big)
    stp += both.mean()
    return MCResult(float(tgt), float(stp), float(1 - tgt - stp))
