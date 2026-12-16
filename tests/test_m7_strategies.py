from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd
import pytest

from niftybot.broker.base import Tick
from niftybot.clock import IST
from niftybot.market_data.candles import CandleBuilder, StaleFeed
from niftybot.market_data.indicators import atr, opening_range, prior_high, session_vwap
from niftybot.strategy.base import MarketContext
from niftybot.strategy.filters import entry_blocked
from niftybot.strategy.intraday import to_option_signal
from niftybot.strategy.regime import RegimeModel, classify, trend_label
from niftybot.strategy.swing_etf import SwingETF
from niftybot.strategy.swing_stock import SwingStock
from niftybot.strategy.trend_orb import TrendORB
from niftybot.strategy.vwap_revert import VWAPRevert


def daily(closes, start="2024-01-01"):
    idx = pd.bdate_range(start, periods=len(closes), tz=IST)
    c = np.asarray(closes, float)
    return pd.DataFrame({"open": c, "high": c * 1.005, "low": c * 0.995, "close": c,
                         "volume": 1.0}, index=idx)


def test_indicators():
    df = daily([100] * 20 + [110])
    assert prior_high(df["high"], 20).iloc[-1] == pytest.approx(100.5)
    a = atr(daily(np.linspace(100, 120, 40)), 14).iloc[-1]
    assert 0.9 < a < 1.6
    idx = pd.date_range("2024-01-02 09:15", periods=3, freq="5min", tz=IST)
    b = pd.DataFrame({"open": [10, 11, 12], "high": [10, 11, 12], "low": [10, 11, 12],
                      "close": [10, 11, 12], "volume": [1, 1, 2]}, index=idx)
    assert session_vwap(b).iloc[-1] == pytest.approx((10 + 11 + 24) / 4)
    assert opening_range(b, time(9, 20)) == (11, 10)


def test_swing_entry_regime_and_manage(settings):
    st = SwingETF(settings.swing)
    up = list(np.linspace(100, 130, 260)) + [135]
    bars = {"NIFTYBEES": daily(up), "BANKBEES": daily(up), "GOLDBEES": daily([100] * 261)}
    ctx = MarketContext(datetime(2025, 1, 1, 15, 20, tzinfo=IST), bars)
    sigs = st.on_bar(ctx)
    syms = {s.instrument for s in sigs}
    assert syms == {"NIFTYBEES", "BANKBEES"}            # GOLDBEES flat: no breakout
    s = sigs[0]
    assert s.product == "DELIVERY" and s.stop < s.entry and s.target > s.entry
    assert (s.target - s.entry) / (s.entry - s.stop) == pytest.approx(2.0, abs=0.01)
    ctx.extra["held"] = {"NIFTYBEES"}
    assert "NIFTYBEES" not in {x.instrument for x in st.on_bar(ctx)}
    # regime off: index below its 200-day SMA → no entries
    down = list(np.linspace(130, 100, 260)) + [101]
    ctx2 = MarketContext(ctx.now, {"NIFTYBEES": daily(down), "BANKBEES": daily(up)})
    assert st.on_bar(ctx2) == []
    acts = st.manage(ctx, {"BANKBEES": 100.0})
    assert acts[0].kind == "move_stop" and acts[0].price > 100
    acts = st.manage(ctx2, {"NIFTYBEES": 90.0})
    assert acts[0].kind == "exit" and acts[0].reason == "ema_exit"


def test_swing_stock_momentum_and_blackout(settings):
    cfg = settings.swing.model_copy(update={"momentum_top_n": 2})
    bars = {}
    for i, sym in enumerate(["A", "B", "C"]):
        bars[sym] = daily(np.linspace(100, 100 + 40 * (i + 1), 300)
                          + np.random.default_rng(i).normal(0, 0.5, 300))
    bars["NIFTYBEES"] = daily(np.linspace(100, 130, 300))
    st = SwingStock(cfg, ["A", "B", "C"])
    now = datetime(2025, 3, 3, 15, 20, tzinfo=IST)
    ctx = MarketContext(now, bars)
    assert set(st.eligible(ctx)) == {"B", "C"}
    ctx.extra["results_dates"] = {"C": [now.date() + timedelta(days=3)]}
    assert st.eligible(ctx) == ["B"]


def test_regime_label_model_and_classify():
    assert trend_label(105, 101, 99, 3) == 1
    assert trend_label(103, 101, 99, 3) == 0
    assert trend_label(95, 101, 99, 3) == 1
    rng = np.random.default_rng(0)
    X = pd.DataFrame({"gap_atr": rng.normal(size=400), "orw_atr": rng.normal(size=400)})
    y = (X["orw_atr"] + rng.normal(0, 0.3, 400) > 0.5).astype(int)
    m = RegimeModel().fit(X, y)
    assert m.p_trend({"gap_atr": 0, "orw_atr": 2}) > 0.9
    assert m.p_trend({"gap_atr": 0, "orw_atr": -2}) < 0.1
    assert 0 < m.p_trend({}) < 1                        # missing → imputed means
    assert RegimeModel().p_trend({"x": 1}) == 0.5        # untrained → no trades
    assert classify(0.65, 0.6, 0.4) == "trend"
    assert classify(0.35, 0.6, 0.4) == "range"
    assert classify(0.5, 0.6, 0.4) == "none"


def orb_ctx(close, vwap, breadth=None, now=datetime(2026, 1, 5, 10, 0, tzinfo=IST)):
    return MarketContext(now, {}, {"fut_symbol": "F", "or": (100.0, 90.0), "close": close,
                                   "vwap": vwap, "sigma5": 0.001, "atr5": 2.0,
                                   "breadth": breadth, "p_trend": 0.7})


def test_trend_orb(settings):
    s = TrendORB(settings.trend_orb)
    sig = s.on_bar(orb_ctx(101, 97))
    assert sig.side == "BUY"
    assert sig.stop == 97                              # VWAP is closer than mid (95)
    assert sig.target == pytest.approx(101 + 1.5 * 4)
    assert sig.partial_at_r == 1.5 and sig.trail_dist == 4.0
    assert s.on_bar(orb_ctx(101, 97)) is None          # one per day
    s2 = TrendORB(settings.trend_orb)
    assert s2.on_bar(orb_ctx(100.02, 97)) is None      # not beyond k·σ
    assert s2.on_bar(orb_ctx(101, 102)) is None        # wrong side of VWAP
    assert s2.on_bar(orb_ctx(101, 97, breadth=-0.3)) is None
    sh = s2.on_bar(orb_ctx(88, 91, breadth=-0.2))
    assert sh.side == "SELL" and sh.stop == 91


def rev_ctx(close, vwap, dev, **kw):
    x = {"fut_symbol": "F", "close": close, "vwap": vwap,
         "dev_series": pd.Series(dev, dtype=float)}
    x.update(kw)
    return MarketContext(datetime(2026, 1, 5, 11, tzinfo=IST), {}, x)


def test_vwap_revert(settings):
    v = VWAPRevert(settings.vwap_revert)
    dev = [1, -1, 1, -1, 1, -1, 1, -1]                 # σ ≈ 1.07
    sig = v.on_bar(rev_ctx(102.5, 100, dev))
    assert sig.side == "SELL" and sig.target == 100 and sig.stop == pytest.approx(103.2, abs=0.1)
    v2 = VWAPRevert(settings.vwap_revert)
    assert v2.on_bar(rev_ctx(101, 100, dev)) is None               # |z| < 2
    assert v2.on_bar(rev_ctx(104, 100, dev)) is None               # beyond the stop
    assert v2.on_bar(rev_ctx(97.5, 100, dev, vix=15, vix_mean20=14)) is None
    assert v2.on_bar(rev_ctx(97.5, 100, dev, oi_band=(98, 105))) is None
    assert v2.on_bar(rev_ctx(97.5, 100, dev)).side == "BUY"


def test_filters(settings):
    s = settings.model_copy(update={"events": [
        {"date": "2026-01-05", "time": "11:00", "kind": "us_cpi", "name": "CPI"},
        {"date": "2026-01-06", "time": "10:00", "kind": "rbi", "name": "RBI"}]})
    t = lambda h, m, d=5: datetime(2026, 1, d, h, m, tzinfo=IST)  # noqa: E731
    assert entry_blocked(s, t(9, 40)) == "outside entry window"
    assert entry_blocked(s, t(14, 50)) == "outside entry window"
    assert "within 30 min" in entry_blocked(s, t(10, 35))
    assert entry_blocked(s, t(11, 31)) is None
    assert entry_blocked(s, t(14, 0, 6)) == "rbi day"
    assert entry_blocked(s, t(12, 0), vix_open=14, vix_now=15.3) == "VIX jumped intraday"


def test_option_mapping(settings):
    s = TrendORB(settings.trend_orb).on_bar(orb_ctx(88, 91, breadth=-0.2))
    o = to_option_signal(s, "NIFTY-PE", 300, -0.65)
    assert o.side == "BUY" and o.instrument == "NIFTY-PE"   # short view → put BUY
    assert o.stop == pytest.approx(300 - 0.65 * 3, abs=0.01)
    assert o.target == pytest.approx(300 + 0.65 * 4.5, abs=0.01)


def test_candles_and_stale_feed():
    cb = CandleBuilder(5)
    t0 = datetime(2026, 1, 5, 9, 15, tzinfo=IST)
    for i, px in enumerate([100, 102, 99, 101]):
        cb.on_tick(Tick("X", t0 + timedelta(minutes=i), px, 10))
    closed = cb.on_tick(Tick("X", t0 + timedelta(minutes=5), 103, 5))
    assert (closed.open, closed.high, closed.low, closed.close, closed.volume) == \
        (100, 102, 99, 101, 40)
    sf = StaleFeed(30)
    sf.on_tick(t0)
    assert not sf.check(t0 + timedelta(seconds=29))
    assert sf.check(t0 + timedelta(seconds=30))
    assert not sf.check(t0 + timedelta(seconds=40))   # alert once
    assert date(2026, 1, 5).weekday() == 0
