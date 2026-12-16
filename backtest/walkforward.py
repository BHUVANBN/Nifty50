"""Rolling walk-forward: fit on `train_years`, test on the next `test_months`,
step `step_months`; the latest `holdout_months` stay untouched until the final
check. The regime model is fitted inside each training window only."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date

import pandas as pd

from backtest.metrics import compute
from backtest.runner import BacktestResult, build_features, run_intraday
from niftybot.config import Settings
from niftybot.strategy.regime import RegimeModel


@dataclass
class Window:
    train_start: date
    train_end: date
    test_start: date
    test_end: date


def windows(first: date, last: date, train_years: float = 2, test_months: int = 6,
            step_months: int = 6, holdout_months: int = 6) -> tuple[list[Window], Window | None]:
    off = pd.DateOffset
    hold_start = (pd.Timestamp(last) - off(months=holdout_months) + pd.Timedelta(days=1)).date()
    out = []
    ts = pd.Timestamp(first) + off(months=int(round(train_years * 12)))
    while True:
        te = ts + off(months=test_months) - pd.Timedelta(days=1)
        if te.date() >= hold_start:
            break
        out.append(Window((ts - off(months=int(round(train_years * 12)))).date(),
                          (ts - pd.Timedelta(days=1)).date(), ts.date(), te.date()))
        ts = ts + off(months=step_months)
    hold = Window(first, hold_start - pd.Timedelta(days=1).to_pytimedelta(), hold_start, last) \
        if holdout_months else None
    return out, hold


def fit_regime(feats: pd.DataFrame, start: date, end: date) -> RegimeModel | None:
    tr = feats[(feats.index.date >= start) & (feats.index.date <= end)]
    if len(tr) < 60 or tr["label"].nunique() < 2:
        return None
    return RegimeModel().fit(tr, tr["label"])


def window_passes(m, min_trades: int = 0) -> bool:
    return (m.expectancy_rs > 0 and m.sharpe > 1 and m.max_drawdown < 0.15
            and m.trades >= min_trades)


def run_intraday_walkforward(settings: Settings, df5: pd.DataFrame, vix: pd.Series | None,
                             start: date, end: date, train_years: float = 2,
                             include_holdout: bool = False, use_mc: bool = True) -> BacktestResult:
    """Runs every test window with a model fitted on its own training window and
    stitches the results. If the data are too short for `train_years`, the
    training window shrinks to 1 year and the report says so."""
    feats = build_features(df5, settings, vix)
    first = max(start, df5.index[0].date())
    ws, hold = windows(first, end, train_years)
    note_short = None
    if len(ws) < 5 and train_years > 1:
        ws, hold = windows(first, end, 1)
        note_short = (f"data from {first} allow only {len(ws)} windows with a 1-year "
                      f"training window (spec wants 2 years and ≥ 5 windows)")
    if include_holdout and hold:   # the final check only
        ws = ws + [Window(ws[-1].train_start if ws else first, hold.train_end,
                          hold.test_start, hold.test_end)]
    parts, per_window = [], []
    capital = settings.backtest.initial_capital
    for w in ws:
        model = fit_regime(feats, w.train_start, w.train_end)
        r = run_intraday(settings, df5, w.test_start, w.test_end, model, vix, capital=capital,
                         use_mc=use_mc)
        m = compute(r.equity, r.trades, capital, rf=settings.backtest.risk_free_rate,
                    mc_paths=1000) if len(r.equity) > 1 else None
        per_window.append((w, m, r))
        parts.append(r)
    eq = _chain(parts, capital)
    trades = pd.concat([r.trades for r in parts if not r.trades.empty], ignore_index=True) \
        if any(not r.trades.empty for r in parts) else pd.DataFrame()
    rejects = sum((r.rejects for r in parts), start=Counter())
    notes = [f"walk-forward windows: {len(ws)}; holdout untouched: "
             f"{hold.test_start} → {hold.test_end}" if hold else "no holdout"]
    if note_short:
        notes.append(note_short)
    for w, m, r in per_window:
        tag = "PASS" if (m and window_passes(m)) else "FAIL"
        notes.append(f"window test {w.test_start}→{w.test_end} (train {w.train_start}→"
                     f"{w.train_end}): {tag}; trades {m.trades if m else 0}, "
                     f"Sharpe {m.sharpe if m else 0:.2f}, DD {m.max_drawdown if m else 0:.1%}; "
                     + "; ".join(r.notes))
    if not use_mc:
        notes.insert(0, "DIAGNOSTIC: pre-trade Monte Carlo check DISABLED (not the spec'd system)")
    name = "t4_futures_walkforward" + ("" if use_mc else "_no_mc")
    res = BacktestResult(name, eq, trades, rejects, sum(r.halts for r in parts),
                         sum(r.signals for r in parts), notes)
    res.extra["windows"] = per_window
    return res


def _chain(parts: list[BacktestResult], capital: float) -> pd.Series:
    """Chain window equity curves: each window starts from the previous end."""
    out = []
    level = capital
    for r in parts:
        if r.equity.empty:
            continue
        e = r.equity / capital * level
        out.append(e)
        level = float(e.iloc[-1])
    return pd.concat(out) if out else pd.Series(dtype=float)
