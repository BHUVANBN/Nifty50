"""M6 acceptance: integration tests with PaperBroker for full fill, partial fill,
stop rejection, loss-limit halt, /kill, the stop watchdog, crash-restart
flattening and the 15:10 square-off."""

from datetime import date, datetime

import pytest

from niftybot.broker.base import Tick
from niftybot.clock import IST
from niftybot.main import build_app
from niftybot.notifier.router import Incoming
from niftybot.strategy.base import Signal

from .conftest import ETF, FUT, OPT

SYM = "NIFTY-FUT"


def mk(settings, clock, journal=None, **exec_over):
    s = settings if settings.paper_capital != 500_000 else settings.model_copy(
        update={"paper_capital": 1_000_000})
    if exec_over:
        s = s.model_copy(update={"execution": s.execution.model_copy(update=exec_over)})
    a = build_app(s, clock, instruments={i.symbol: i for i in (FUT, ETF, OPT)}, journal=journal)
    step(a, 25850)
    return a


def step(app, px, dt=1.0, sym=SYM):
    app.clock.advance(dt)
    app.broker.on_tick(Tick(sym, app.clock.now(), px))
    app.tick()


def sig(**kw):
    base = dict(strategy="trend_orb", instrument=SYM, side="BUY", entry=25840, stop=25790,
                target=25940, p_win=0.55, reason="test", product="INTRADAY",
                sleeve="t4_futures")
    base.update(kw)
    return Signal(**base)


def texts(app):
    return "\n".join(app.outbox.history)


def stop_order(app):
    return next(o for o in app.broker.orders() if o.order_type == "SL_LIMIT")


@pytest.fixture
def app(settings, clock):
    return mk(settings, clock)


def test_full_fill_places_stop_within_2s_and_target_exit(app):
    mt = app.execution.handle_signal(sig())
    assert mt is not None
    step(app, 25845)
    assert mt.entry_filled == 0
    step(app, 25838)                                  # touched → fills at 25839
    assert mt.entry_filled == 65
    st = stop_order(app)
    fill_ts = app.broker.get_order(mt.entry_oid).fills[0].ts
    assert st.placed_at is not None and (st.placed_at - fill_ts).total_seconds() <= 2
    assert st.qty == 65 and st.trigger == 25790 and st.price == pytest.approx(25712.6, abs=0.1)
    assert "[PAPER] TRADE PLACED — NIFTY-FUT" in texts(app)
    step(app, 25900)
    step(app, 25941)                                  # target → aggressive exit
    step(app, 25945)
    assert mt.done
    t = app.journal.closed_trades()[0]
    assert t["exit_reason"] == "target" and t["net_pnl"] > 0
    assert stop_order(app).status == "CANCELLED"
    assert app.broker.is_flat()
    assert "EXIT — NIFTY-FUT" in texts(app)
    assert app.execution.reconcile() == []


def test_partial_fill_stop_covers_filled_qty(settings, clock):
    a = mk(settings, clock)
    a.broker.fill_cap = 65
    mt = a.execution.handle_signal(sig(entry=25840, stop=25790, target=25940))
    # lift capital so the engine sizes 2 lots
    assert mt.dec.lots == 1
    a2 = mk(settings.model_copy(update={"paper_capital": 2_000_000}), clock)
    a2.broker.fill_cap = 65
    mt = a2.execution.handle_signal(sig())
    assert mt.dec.qty == 130
    step(a2, 25838)
    assert mt.entry_filled == 65
    assert stop_order(a2).qty == 65                  # protects only what filled
    step(a2, 25838)
    assert mt.entry_filled == 130 and stop_order(a2).qty == 130
    assert len([o for o in a2.broker.orders() if o.order_type == "SL_LIMIT"]) == 1


def test_partial_then_timeout_keeps_stop_for_filled(settings, clock):
    a = mk(settings.model_copy(update={"paper_capital": 2_000_000}), clock)
    a.broker.fill_cap = 65
    mt = a.execution.handle_signal(sig())
    step(a, 25838)
    step(a, 25845, dt=200)                           # past 180 s timeout
    assert a.broker.get_order(mt.entry_oid).status == "CANCELLED"
    assert mt.entry_filled == 65 and stop_order(a).qty == 65 and stop_order(a).working


def test_entry_timeout_and_runaway(app):
    mt = app.execution.handle_signal(sig())
    step(app, 25850, dt=181)
    assert app.broker.get_order(mt.entry_oid).status == "CANCELLED" and mt.done
    app2_mt = app.execution.handle_signal(sig())
    step(app, 25866)                                  # 0.5R = 25 pts past entry
    assert app.broker.get_order(app2_mt.entry_oid).status == "CANCELLED"


def test_stop_rejection_exits_and_alerts(app):
    app.broker.reject_next_stops = 1
    mt = app.execution.handle_signal(sig())
    step(app, 25838)
    assert "stop rejected" in texts(app)
    step(app, 25835)
    assert mt.done and app.broker.is_flat()
    assert app.journal.closed_trades()[0]["exit_reason"] == "stop"


def test_stop_watchdog_fires_after_5s(app):
    mt = app.execution.handle_signal(sig())
    step(app, 25838)
    step(app, 25700)                                  # gaps through trigger AND limit
    st = stop_order(app)
    assert st.status == "OPEN" and st.filled_qty == 0  # triggered but unfilled
    for _ in range(4):
        step(app, 25700)
    assert not mt.closing
    step(app, 25700)                                  # 5 s after breach
    assert mt.closing and "exiting" in texts(app)
    step(app, 25690)
    assert mt.done and app.broker.is_flat()


def test_watchdog_is_the_stop_when_broker_refuses_stop_orders(settings, clock):
    a = mk(settings, clock, broker_supports_stop_orders=False)
    mt = a.execution.handle_signal(sig())
    step(a, 25838)
    assert not any(o.order_type == "SL_LIMIT" for o in a.broker.orders())
    assert mt.watchdog_only
    step(a, 25789)
    assert mt.closing
    step(a, 25785)
    assert mt.done and a.journal.closed_trades()[0]["exit_reason"] == "stop"


def test_partial_take_profit_and_trail(settings, clock):
    a = mk(settings.model_copy(update={"paper_capital": 2_000_000}), clock)
    mt = a.execution.handle_signal(sig(target=25915, partial_at_r=1.5, trail_dist=30,
                                       p_win=0.6))
    a.risk.mc = lambda s: None
    if mt is None:  # EV at 1.5R can be negative; use a 2R target with partial at 1.5R
        mt = a.execution.handle_signal(sig(partial_at_r=1.5, trail_dist=30))
    step(a, 25838)
    step(a, 25916)                                     # 1.5R → half out, stop to breakeven
    step(a, 25920)
    assert mt.partial_done and mt.open_qty == mt.dec.qty // 2
    # breakeven, then trailed: best 25920 - 30 = 25890
    assert stop_order(a).trigger == 25890 and stop_order(a).qty == mt.open_qty
    step(a, 25990)                                     # trail: 25990 - 30 = 25960
    assert stop_order(a).trigger == 25960
    step(a, 25955)
    step(a, 25955)
    assert mt.done
    t = a.journal.closed_trades()[0]
    assert t["exit_reason"] == "trail" and t["net_pnl"] > 0


def test_square_off_at_1510(app, clock):
    mt = app.execution.handle_signal(sig())
    step(app, 25838)
    clock.set(datetime(2026, 12, 16, 15, 9, 58, tzinfo=IST))
    step(app, 25850)                                   # 15:09:59
    assert not mt.closing
    step(app, 25850)                                   # 15:10:00
    assert mt.closing and mt.exit_reason == "time"
    # price moves away from the aggressive limit; retried every 10 s until flat
    exit_oid = mt.exit_oids[-1]
    px = app.broker.get_order(exit_oid).price
    for _ in range(9):
        step(app, px - 100)
    assert app.broker.get_order(exit_oid).working
    step(app, px - 100)                                # 10 s → cancel + re-price
    assert app.broker.get_order(exit_oid).status == "CANCELLED"
    step(app, px - 100)
    assert mt.done and app.broker.is_flat()
    assert app.journal.closed_trades()[0]["exit_reason"] == "time"


def test_square_off_leaves_delivery_alone(app):
    step(app, 280, sym="NIFTYBEES")
    s = Signal("swing_etf", "NIFTYBEES", "BUY", 280, 270, 300, 0.5, "", "DELIVERY",
               "t1_etf_swing")
    mt = app.execution.handle_signal(s)
    step(app, 280, sym="NIFTYBEES")
    assert mt.entry_filled > 0
    app.execution.square_off()
    step(app, 280, sym="NIFTYBEES")
    assert not mt.closing and not app.broker.is_flat(intraday_only=False)


def test_kill_command_flattens_and_halts(app):
    o = app.router.owner
    app.router.owner = 111
    mt = app.execution.handle_signal(sig())
    step(app, 25838)
    reply = app.router.handle(Incoming(111, 1, "/kill"))
    assert "KILL SWITCH" in reply.text
    assert app.controller.state.halted
    assert all(not x.working or x.tag.startswith("exit") for x in app.broker.orders())
    step(app, 25830)
    assert mt.done and app.broker.is_flat()
    assert app.journal.closed_trades()[0]["exit_reason"] == "kill"
    assert not app.execution.handle_signal(sig())   # halted → rejected
    assert "halted" in app.journal._rows(
        __import__("sqlalchemy").text("select reject_reason from signals order by id desc"))[0][
        "reject_reason"]
    assert "Resumed" in app.router.handle(Incoming(111, 2, "/resume")).text  # manual: no lock
    app.router.owner = o


def test_daily_loss_limit_halts_until_next_trading_day(settings, clock):
    a = mk(settings.model_copy(update={"paper_capital": 2_000_000}), clock)
    # base 1.6M tradable; daily limit 1.5% = ₹24,000. 2 lots gapping 240 pts ≈ ₹31k.
    mt = a.execution.handle_signal(sig())
    step(a, 25838)
    for _ in range(3):
        step(a, 25600)
    assert a.controller.state.halted
    assert "daily loss limit" in a.controller.state.halt_reason
    assert a.controller.state.halt_until == date(2026, 12, 17)
    assert "KILL SWITCH" in texts(a)
    step(a, 25600)
    assert mt.done and a.broker.is_flat()
    assert a.journal.closed_trades()[0]["exit_reason"] == "kill"
    a.router.owner = 111
    assert "Cannot resume" in a.router.handle(Incoming(111, 1, "/resume")).text
    a.clock.set(datetime(2026, 12, 17, 9, 0, tzinfo=IST))
    assert "Resumed" in a.router.handle(Incoming(111, 2, "/resume")).text


def test_weekly_halt_lasts_until_next_week(settings, clock):
    from niftybot.killswitch import next_week_start
    assert next_week_start(date(2026, 12, 16), []) == date(2026, 12, 21)
    assert next_week_start(date(2026, 12, 16), [date(2026, 12, 21)]) == date(2026, 12, 22)


def test_reconciliation_mismatch_triggers_kill(app):
    # a position appears at the broker that the journal knows nothing about
    app.broker.place_limit(SYM, "BUY", 65, 25850, "INTRADAY")
    step(app, 25850)
    problems = app.execution.reconcile()
    assert problems and app.controller.state.halted
    assert "reconciliation mismatch" in texts(app)
    step(app, 25840)
    step(app, 25840)
    assert app.broker.is_flat()


def test_crash_restart_flattens_unconfirmed_and_adopts_protected(settings, clock, journal):
    a = mk(settings.model_copy(update={"paper_capital": 2_000_000}), clock, journal=journal)
    mt = a.execution.handle_signal(sig())
    step(a, 25838)
    assert mt.entry_filled == 130
    # crash: new process, same broker and journal
    b = build_app(a.settings, clock, broker=a.broker, journal=journal)
    assert b.execution.recover() == []                  # stop confirmed → adopted
    assert len(b.execution.active()) == 1
    # now a second crash where the stop has vanished at the broker
    a.broker.cancel(stop_order(a).id)
    c = build_app(a.settings, clock, broker=a.broker, journal=journal)
    flattened = c.execution.recover()
    assert flattened == ["NIFTY-FUT 130"]
    assert "restart: stop not confirmed" in "\n".join(c.outbox.history)
    step(c, 25830)
    assert a.broker.is_flat()
    assert c.execution.reconcile() == []


def test_journal_records_everything(app):
    mt = app.execution.handle_signal(sig())
    app.execution.handle_signal(sig(target=25860))      # rejected R:R
    step(app, 25838)
    step(app, 25945)
    step(app, 25945)
    assert mt.done
    from sqlalchemy import text
    sigs = app.journal._rows(text("select taken, reject_reason from signals"))
    assert [s["taken"] for s in sigs] == [1, 0] or [s["taken"] for s in sigs] == [True, False]
    kinds = {r["kind"] for r in app.journal._rows(text("select kind from orders"))}
    assert kinds == {"entry", "stop", "target"}
    assert len(app.journal._rows(text("select * from fills"))) == 2


def test_delivery_gtt_recreated_and_moved(app):
    from niftybot.execution.orders import ensure_delivery_stops, exit_position, move_stop
    step(app, 280, sym="NIFTYBEES")
    s = Signal("swing_etf", "NIFTYBEES", "BUY", 280, 270, 300, 0.5, "", "DELIVERY",
               "t1_etf_swing")
    mt = app.execution.handle_signal(s)
    step(app, 280, sym="NIFTYBEES")
    st = stop_order(app)
    app.broker.cancel(st.id)                             # GTT vanished overnight
    assert ensure_delivery_stops(app.execution) == ["NIFTYBEES"]
    assert stop_order_for(app, mt).working
    assert move_stop(app.execution, "NIFTYBEES", 275)
    assert stop_order_for(app, mt).trigger == 275
    assert not move_stop(app.execution, "NIFTYBEES", 260)  # never lowered
    assert exit_position(app.execution, "NIFTYBEES", "ema_exit")
    step(app, 281, sym="NIFTYBEES")
    assert mt.done and app.journal.closed_trades()[0]["exit_reason"] == "ema_exit"


def stop_order_for(app, mt):
    return next(o for o in app.broker.orders() if o.id == mt.stop_oid)
