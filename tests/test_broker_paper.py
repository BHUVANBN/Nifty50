import pytest

from niftybot.broker.base import BrokerError, OrderRejected, Throttle, with_retry
from niftybot.risk.costs import order_charges

from .conftest import tick


def test_limit_buy_fills_when_touched_with_slippage(paper, clock):
    tick(paper, clock, "NIFTY-FUT", 25850)
    oid = paper.place_limit("NIFTY-FUT", "BUY", 65, 25840, "INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25845)
    assert paper.get_order(oid).status == "OPEN"
    tick(paper, clock, "NIFTY-FUT", 25839)
    o = paper.get_order(oid)
    assert o.status == "FILLED" and o.avg_price == 25840.0  # min(limit, ltp)+1
    assert paper.positions()[0].qty == 65


def test_market_and_bad_orders_prohibited(paper):
    with pytest.raises(OrderRejected):
        paper._check_order("MARKET", 100, 1)
    with pytest.raises(OrderRejected):
        paper.place_limit("NIFTY-FUT", "BUY", 65, 0, "INTRADAY")
    with pytest.raises(OrderRejected):  # stop limit on wrong side of trigger
        paper.place_stop("NIFTY-FUT", "SELL", 65, trigger=25790, limit=25800,
                         product="INTRADAY")


def test_throttle_two_per_second(paper, clock):
    t0 = clock.monotonic()
    for _ in range(6):
        paper.place_limit("NIFTYBEES", "BUY", 1, 100, "DELIVERY")
    times = [ts for ts, a, _ in paper.order_log]
    # 6 orders at 2/s need at least 2 seconds of (fake) time
    assert clock.monotonic() - t0 >= 2.0
    for i in range(2, len(times)):
        assert (times[i] - times[i - 2]).total_seconds() >= 1.0 - 1e-6


def test_throttle_unit():
    now = [0.0]
    th = Throttle(2, now=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    for _ in range(5):
        th.acquire()
    assert now[0] >= 2.0


def test_retry_network_only():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise BrokerError("timeout")
        return "ok"
    assert with_retry(flaky, sleep=lambda s: None) == "ok" and len(calls) == 3

    rej = []

    def rejected():
        rej.append(1)
        raise OrderRejected("no")
    with pytest.raises(OrderRejected):
        with_retry(rejected, sleep=lambda s: None)
    assert len(rej) == 1


def test_stop_limit_triggers_and_gaps(paper, clock):
    tick(paper, clock, "NIFTY-FUT", 25800)
    paper.place_limit("NIFTY-FUT", "BUY", 65, 25800, "INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25800)
    sid = paper.place_stop("NIFTY-FUT", "SELL", 65, trigger=25750, limit=25740,
                           product="INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25760)
    assert paper.get_order(sid).status == "TRIGGER_PENDING"
    tick(paper, clock, "NIFTY-FUT", 25700)  # gap through the limit: no fill
    assert paper.get_order(sid).status == "OPEN" and paper.get_order(sid).filled_qty == 0


def test_futures_cash_is_realised_pnl_minus_charges(paper, clock, settings):
    cash0 = paper.funds().net_cash
    tick(paper, clock, "NIFTY-FUT", 25800)
    paper.place_limit("NIFTY-FUT", "BUY", 65, 25800, "INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25800)
    assert paper.funds().used_margin > 0
    paper.place_limit("NIFTY-FUT", "SELL", 65, 25900, "INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25900)
    c1 = order_charges(settings.costs, "FUT", "INTRADAY", "BUY", 65, 25801)
    c2 = order_charges(settings.costs, "FUT", "INTRADAY", "SELL", 65, 25899)
    assert paper.funds().net_cash == pytest.approx(cash0 + 98 * 65 - c1 - c2, abs=0.02)
    assert paper.is_flat()


def test_cost_model_values(settings):
    c = settings.costs
    # futures sell: 20 brokerage + 0.05% STT dominates
    v = 65 * 25800
    sell = order_charges(c, "FUT", "INTRADAY", "SELL", 65, 25800)
    assert sell == pytest.approx(20 + 0.0005 * v + 0.0000173 * v + 1e-6 * v
                                 + 0.18 * (20 + 0.0000173 * v + 1e-6 * v), abs=0.05)
    # delivery buy of ₹10,000: brokerage min(20, max(5, 10)) = 10, STT 0.1%, stamp 0.015%
    b = order_charges(c, "EQ", "DELIVERY", "BUY", 100, 100)
    assert b == pytest.approx(10 + 10 + 0.297 + 0.01 + 0.18 * (10 + 0.297 + 0.01) + 1.5, abs=0.05)
    s = order_charges(c, "EQ", "DELIVERY", "SELL", 100, 100)
    assert s > b - 1.5 + 13 - 0.01  # DP charge on sells
