from datetime import date

import numpy as np
import pandas as pd
import pytest

from backtest.metrics import compute, deflated_sharpe, max_drawdown, mc_drawdown
from backtest.montecarlo import limit_scale
from backtest.reports import trial_count, write_report
from backtest.runner import build_features, run_intraday, run_swing
from backtest.sensitivity import is_plateau
from backtest.synthetic import daily_etfs, intraday_future
from backtest.walkforward import windows
from niftybot.broker.backtest import bar_path
from niftybot.strategy.base import Signal
from niftybot.strategy.swing_etf import SwingETF


class OneShot(SwingETF):
    """Buys NIFTYBEES once at the close on a chosen day."""

    def __init__(self, cfg, day):
        super().__init__(cfg)
        self.day = day

    def regime_on(self, ctx):
        return True

    def on_bar(self, ctx):
        if ctx.now.date() != self.day:
            return []
        c = float(ctx.bars["NIFTYBEES"]["close"].iloc[-1])
        return [Signal("oneshot", "NIFTYBEES", "BUY", c, c * 0.95, c * 1.10, 0.5, "t",
                       "DELIVERY", "t1_etf_swing")]

    def manage(self, ctx, held):
        return []


def test_bar_path():
    assert bar_path(10, 12, 9, 11) == [10, 9, 12, 11]
    assert bar_path(10, 12, 9, 9.5) == [10, 12, 9, 9.5]
    p = bar_path(10, 12, 9, 11, steps=2)
    assert p == [10, 9.5, 9, 10.5, 12, 11.5, 11]


def test_no_lookahead_fill_time(settings):
    data = daily_etfs(date(2023, 1, 1), date(2024, 9, 1), seed=3)
    days = [d.date() for d in data["NIFTYBEES"].index]
    sig_day = days[300]
    nxt = data["NIFTYBEES"].iloc[301]
    close = float(data["NIFTYBEES"]["close"].iloc[300])
    from backtest import runner
    captured = {}
    orig = runner._collect

    def spy(app, name, equity, halts, notes):
        captured["app"] = app
        return orig(app, name, equity, halts, notes)
    runner._collect = spy
    try:
        run_swing(settings, data, days[295], days[305], strategy=OneShot(settings.swing, sig_day))
    finally:
        runner._collect = orig
    app = captured["app"]
    entry = next(o for o in app.broker.orders() if o.tag == "oneshot")
    if nxt["low"] <= close:
        assert entry.fills and entry.fills[0].ts.date() == days[301]
        assert entry.fills[0].charges > 0
        assert entry.fills[0].price <= close + 0.02 + 1e-9
    else:
        assert not entry.fills


def test_metrics():
    eq = pd.Series([100, 110, 99, 120], index=pd.date_range("2024-01-01", periods=4))
    assert max_drawdown(eq) == pytest.approx(0.1)
    rng = np.random.default_rng(1)
    r = pd.Series(rng.normal(0.001, 0.01, 750))
    p1, x1 = deflated_sharpe(r, 1)
    p50, x50 = deflated_sharpe(r, 50)
    assert p50 < p1 and x50 < x1                       # more trials → harsher
    dd = mc_drawdown([100, -50, 80, -120, 60] * 20, 10_000, paths=2000)
    assert 0 < dd < 0.2
    assert limit_scale(0.2, 0.1) == 2.0 and limit_scale(0.05, 0.1) == 1.0
    assert is_plateau([(1, 0.9), (2, 1.0), (3, 0.85)], 1)
    assert not is_plateau([(1, 0.1), (2, 1.0), (3, 0.2)], 1)


def test_walkforward_windows():
    ws, hold = windows(date(2015, 1, 1), date(2026, 11, 30))
    assert len(ws) >= 5
    assert ws[0].train_start == date(2015, 1, 1) and ws[0].test_start == date(2017, 1, 1)
    assert all(w.test_end < hold.test_start for w in ws)
    assert hold.test_start == date(2026, 5, 31)
    assert all(b.test_start > a.test_start for a, b in zip(ws, ws[1:], strict=False))


def test_swing_report_files(settings, tmp_path):
    data = daily_etfs(date(2014, 1, 1), date(2016, 6, 30), seed=5)
    r = run_swing(settings, data, date(2015, 1, 1), date(2016, 6, 30))
    exp = tmp_path / "experiments.csv"
    out = write_report(r, settings, tmp_path, synthetic=True,
                       benchmark=data["NIFTYBEES"]["close"], experiments_path=exp)
    assert trial_count("t1_etf_swing", exp) == 0          # synthetic: never logged
    for f in ["report.md", "equity.png", "trades.csv", "equity.csv", "metrics.json"]:
        assert (out / f).exists()
    md = (out / "report.md").read_text()
    assert "SYNTHETIC DATA" in md and "Deflated Sharpe" in md and "Monte Carlo" in md
    write_report(r, settings, tmp_path / "real", synthetic=False, experiments_path=exp)
    assert trial_count("t1_etf_swing", exp) == 1
    if not r.trades.empty:
        assert (r.trades["charges"] > 0).all()
        assert set(r.trades["exit_reason"]) <= {"stop", "trail", "ema_exit", "kill"}


class AlwaysTrend:
    def p_trend(self, f):
        return 0.9


def test_intraday_orb_path_flat_every_day(settings):
    s = settings.model_copy(update={"montecarlo": settings.montecarlo.model_copy(
        update={"paths": 500})})
    df5, vix = intraday_future(date(2024, 1, 1), date(2024, 4, 30), seed=2, p_trend=0.6)
    r = run_intraday(s, df5, date(2024, 2, 1), date(2024, 4, 30), AlwaysTrend(), vix,
                     capital=2_000_000, use_mc=False)
    assert r.extra["modes"].get("trend", 0) > 0
    assert r.signals > 0
    if not r.trades.empty:
        assert set(r.trades["exit_reason"]) <= {"stop", "trail", "target", "time", "kill"}
        opened = pd.to_datetime(r.trades["opened_at"]).dt.date
        closed = pd.to_datetime(r.trades["closed_at"]).dt.date
        assert (opened == closed).all()               # intraday: flat the same day
    m = compute(r.equity, r.trades, 2_000_000, mc_paths=200)
    assert m.trades == len(r.trades)


def test_features_have_labels(settings):
    df5, vix = intraday_future(date(2024, 1, 1), date(2024, 3, 31), seed=4)
    f = build_features(df5, settings, vix)
    assert {"gap_atr", "orw_atr", "label", "vix"} <= set(f.columns)
    assert f["label"].isin([0, 1]).all()
