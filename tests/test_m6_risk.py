"""Risk engine unit tests: each check in order."""

from datetime import datetime

import pytest

from niftybot.clock import IST
from niftybot.main import build_app
from niftybot.risk.montecarlo import MCResult, first_hit
from niftybot.strategy.base import Signal

from .conftest import ETF, FUT, OPT


@pytest.fixture
def big(settings):
    return settings.model_copy(update={"paper_capital": 1_000_000})


@pytest.fixture
def app(big, clock):
    a = build_app(big, clock, instruments={i.symbol: i for i in (FUT, ETF, OPT)})
    a.broker.on_tick(__import__("niftybot.broker.base", fromlist=["Tick"]).Tick(
        "NIFTY-FUT", clock.now(), 25840))
    return a


def fut(entry=25840, stop=25790, target=25940, side="BUY", **kw):
    return Signal("trend_orb", "NIFTY-FUT", side, entry, stop, target, 0.55, "test",
                  "INTRADAY", "t4_futures", **kw)


def test_rr_rejected(app):
    d = app.risk.evaluate(fut(target=25900))
    assert not d.approved and d.reason.startswith("R:R 1.20")


def test_spec_example_negative_ev_after_2026_stt(app):
    """At p_win 0.5 (no track record) a 1.5R/50-pt futures trade loses money after
    0.05% STT and slippage, so the engine rejects it."""
    d = app.risk.evaluate(fut(target=25915))
    assert not d.approved and d.reason.startswith("EV")


def test_approved_one_lot(app):
    d = app.risk.evaluate(fut())
    assert d.approved, d.reason
    assert d.lots == 1 and d.qty == 65 and d.risk_rs == 50 * 65
    assert d.p_win == pytest.approx(0.5)
    assert d.ev > 0


def test_wrong_side_and_option_selling(app):
    assert "wrong side" in app.risk.evaluate(fut(stop=25900)).reason
    s = Signal("x", "NIFTY-CE", "SELL", 200, 220, 170, 0.6, "", "INTRADAY", "t3_options")
    assert "naked option" in app.risk.evaluate(s).reason


def test_mc_rejects_when_stop_first_more_likely(app):
    app.risk.mc = lambda s: MCResult(0.3, 0.6, 0.1)
    assert "Monte Carlo" in app.risk.evaluate(fut()).reason
    app.risk.mc = lambda s: MCResult(0.45, 0.40, 0.15)
    d = app.risk.evaluate(fut())
    assert d.p_win == pytest.approx(0.45)  # lower of MC and shrunk


def test_entry_window_and_halt(app, clock):
    app.controller.halt("test", None)
    assert "halted" in app.risk.evaluate(fut()).reason
    app.controller.state.halted = False
    clock.set(datetime(2026, 12, 16, 14, 50, tzinfo=IST))
    assert "entry window" in app.risk.evaluate(fut()).reason


def test_one_lot_exceeds_budget(settings, clock):
    a = build_app(settings, clock, instruments={FUT.symbol: FUT})  # ₹5L paper capital
    d = a.risk.evaluate(fut())
    assert not d.approved and "1 lot exceeds the risk budget" in d.reason


def test_margin_check(app):
    app.broker.deposit(-900_000)  # leaves ₹100k: budget too small first
    d = app.risk.evaluate(fut())
    assert not d.approved


def test_swing_sizing_and_correlation_cap(app, clock):
    s = Signal("swing_etf", "NIFTYBEES", "BUY", 280, 270, 300, 0.5, "", "DELIVERY",
               "t1_etf_swing")
    d = app.risk.evaluate(s)
    assert d.approved, d.reason
    # 1% of ₹8L = ₹8,000 at ₹10 risk → 800 units; margin cap (60% of 8L = 4.8L) allows it
    assert d.qty == 800
    # an open correlated position consumes the budget
    app.journal.open_trade(signal_id=None, strategy="swing_etf", sleeve="t1_etf_swing",
                           symbol="BANKBEES", side="BUY", product="DELIVERY", qty=100,
                           entry_price=500, stop_price=420, risk_rs=8000,
                           opened_at=clock.now(), paper=True)
    app.risk.correlation = lambda a, b: 0.85
    d = app.risk.evaluate(s)
    assert not d.approved and "correlated" in d.reason


def test_swing_blocked_by_expected_shortfall(app):
    app.risk.week_es = lambda: 0.08
    s = Signal("swing_etf", "NIFTYBEES", "BUY", 280, 270, 300, 0.5, "", "DELIVERY",
               "t1_etf_swing")
    assert "expected shortfall" in app.risk.evaluate(s).reason


def test_shrunk_p_win(app, clock):
    for _ in range(10):
        tid = app.journal.open_trade(signal_id=None, strategy="trend_orb", sleeve="t4_futures",
                                     symbol="NIFTY-FUT", side="BUY", product="INTRADAY", qty=65,
                                     entry_price=1, stop_price=0, risk_rs=100,
                                     opened_at=clock.now(), paper=True)
        app.journal.close_trade(tid, exit_price=1, exit_reason="t", gross_pnl=100,
                                charges=0, closed_at=clock.now())
    # 10 straight wins: (10+10)/(10+20) = 0.667, not 1.0
    assert app.risk.shrunk_p_win("trend_orb") == pytest.approx(20 / 30)
    app.risk.oos_seed = lambda s: (45, 100)
    # 90 more from backtest seed at 45%: (10 + 40.5 + 10) / (100 + 20)
    assert app.risk.shrunk_p_win("trend_orb") == pytest.approx(60.5 / 120)


def test_monte_carlo_first_hit():
    import numpy as np
    rng = np.random.default_rng(1)
    up = np.abs(rng.normal(0.001, 0.0005, size=(60, 75)))
    r = first_hit(up, 6, 69, 100, 99, 101, "BUY", paths=2000, seed=3)
    assert r.p_target > 0.95 and r.p_stop == 0
    flat = np.zeros((60, 75))
    r = first_hit(flat, 6, 69, 100, 99, 101, "BUY", paths=1000)
    assert r.p_open == 1.0
    a = first_hit(up - 0.001, 6, 69, 100, 99, 101, "BUY", paths=1000, seed=7)
    b = first_hit(up - 0.001, 6, 69, 100, 99, 101, "BUY", paths=1000, seed=7)
    assert a == b  # fixed seed → reproducible


def test_var_and_iv():
    import numpy as np

    from niftybot.risk.options_iv import bs_price, implied_vol, option_buy_allowed
    from niftybot.risk.var import portfolio_var
    rng = np.random.default_rng(0)
    r = rng.normal(0, 0.01, size=(500, 2))
    v = portfolio_var(r, np.array([100_000, 50_000]), 500_000, horizon_days=5)
    assert 0 < v.var95 <= v.es95 < 0.1
    p = bs_price(26000, 25800, 20 / 365, 0.065, 0.14, True)
    assert implied_vol(p, 26000, 25800, 20 / 365, 0.065, True) == pytest.approx(0.14, abs=1e-4)
    ok, why = option_buy_allowed(100, 101, 0.14, [0.10, 0.30], 0.003, 0.8)
    assert not ok and "spread" in why
    ok, why = option_buy_allowed(100, 100.2, 0.29, [0.10, 0.30], 0.003, 0.8)
    assert not ok and "IV" in why
    assert option_buy_allowed(100, 100.2, 0.12, [0.10, 0.30], 0.003, 0.8)[0]
