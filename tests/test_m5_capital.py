from datetime import datetime

import pytest

from niftybot.capital.manager import CapitalManager
from niftybot.capital.tiers import TierManager, tier_for
from niftybot.clock import IST
from niftybot.notifier.outbox import Outbox

from .conftest import tick


def journal_fills(paper, journal):
    """Mirror broker fills into the journal (execution does this in production)."""
    for o in paper.orders():
        row = journal.record_order(signal_id=None, trade_id=None, broker_order_id=o.id,
                                   kind="entry", symbol=o.symbol, side=o.side, qty=o.qty,
                                   limit_price=o.price, trigger_price=o.trigger,
                                   status=o.status, ts=o.placed_at)
        for f in o.fills:
            journal.record_fill(row, f.qty, f.price, f.charges, f.cash_delta, f.ts)


@pytest.fixture
def cm(settings, paper, journal, clock):
    box = Outbox()
    m = CapitalManager(settings, paper, journal, clock, box.send)
    m.box = box
    return m


def test_baseline_then_deposit(cm, paper, journal, clock):
    assert cm.check().kind == "baseline"
    clock.advance(60)
    paper.deposit(25_000)
    ev = cm.check()
    assert ev.kind == "deposit" and ev.amount == 25_000
    assert journal.cash_events()[-1]["kind"] == "deposit"
    msg = cm.box.history[-1]
    assert msg.startswith("[PAPER] DEPOSIT DETECTED: ₹25,000")
    assert "New tradable capital" in msg and "New risk per trade" in msg


def test_withdrawal(cm, paper, clock):
    cm.check()
    clock.advance(60)
    paper.deposit(-40_000)
    ev = cm.check()
    assert ev.kind == "withdrawal" and ev.amount == -40_000
    assert "WITHDRAWAL DETECTED: ₹40,000" in cm.box.history[-1]


def test_pnl_and_charges_are_not_cash_events(cm, paper, journal, clock):
    cm.check()
    tick(paper, clock, "NIFTY-FUT", 25800)
    paper.place_limit("NIFTY-FUT", "BUY", 65, 25800, "INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25800)
    assert cm.check() is None            # not flat → skipped
    paper.place_limit("NIFTY-FUT", "SELL", 65, 25700, "INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25700)  # a ~₹6,600 loss plus charges
    journal_fills(paper, journal)
    clock.advance(60)
    assert cm.check() is None
    assert cm.box.history == []


def test_charges_only_change(cm, paper, journal, clock):
    """A scratch trade loses only charges; that is not a withdrawal."""
    cm.check()
    tick(paper, clock, "NIFTYBEES", 280)
    paper.place_limit("NIFTYBEES", "BUY", 10, 280, "INTRADAY")
    tick(paper, clock, "NIFTYBEES", 280)
    paper.place_limit("NIFTYBEES", "SELL", 10, 280, "INTRADAY")
    tick(paper, clock, "NIFTYBEES", 280.04)
    journal_fills(paper, journal)
    _, charges = journal.cash_flow_since(None)
    assert charges > 0
    clock.advance(60)
    assert cm.check() is None


def test_deposit_alongside_pnl(cm, paper, journal, clock):
    cm.check()
    tick(paper, clock, "NIFTY-FUT", 25800)
    paper.place_limit("NIFTY-FUT", "BUY", 65, 25800, "INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25800)
    paper.place_limit("NIFTY-FUT", "SELL", 65, 25900, "INTRADAY")
    tick(paper, clock, "NIFTY-FUT", 25900)
    journal_fills(paper, journal)
    paper.deposit(10_000)
    clock.advance(60)
    ev = cm.check()
    assert ev.kind == "deposit" and ev.amount == pytest.approx(10_000, abs=0.01)


def test_small_gap_below_threshold_ignored(cm, paper, clock):
    cm.check()
    paper.deposit(99)
    clock.advance(60)
    assert cm.check() is None


def test_delivery_holding_is_not_withdrawal(cm, paper, journal, clock):
    cm.check()
    tick(paper, clock, "NIFTYBEES", 280)
    paper.place_limit("NIFTYBEES", "BUY", 100, 280, "DELIVERY")
    tick(paper, clock, "NIFTYBEES", 280)
    journal_fills(paper, journal)
    clock.advance(60)
    assert paper.is_flat(intraday_only=True) and not paper.is_flat(intraday_only=False)
    assert cm.check() is None


def test_tradable_capital_and_risk(cm, settings):
    assert cm.tradable_capital() == pytest.approx(settings.paper_capital * 0.8)
    assert cm.risk_rupees("t4_futures") == pytest.approx(400_000 * 0.005)
    assert cm.sleeve_capital("t4_futures") == pytest.approx(400_000 * 0.4)


def test_tiers(settings):
    assert tier_for(settings, 10_000) == 1
    assert tier_for(settings, 150_000) == 2
    assert tier_for(settings, 300_000) == 3
    assert tier_for(settings, 700_000) == 4
    tm = TierManager(settings, tier=1)
    for _ in range(9):
        assert tm.end_of_day(120_000, validated=lambda s: True) is None
    ch = tm.end_of_day(120_000, validated=lambda s: True)
    assert ch.old == 1 and ch.new == 2
    # not validated → never promotes
    tm2 = TierManager(settings, tier=2)
    for _ in range(20):
        assert tm2.end_of_day(300_000, validated=lambda s: False) is None
    # demote at once
    ch = tm2.end_of_day(90_000, validated=lambda s: True)
    assert ch.new == 1 and ch.live_sleeves == []
    # dip below buffer resets the count
    tm3 = TierManager(settings, tier=1)
    for i in range(15):
        cap = 105_000 if i == 5 else 115_000
        tm3.end_of_day(cap, validated=lambda s: True)
    assert tm3.tier == 1          # only 9 qualifying days since the dip
    tm3.end_of_day(115_000, validated=lambda s: True)
    assert tm3.tier == 2


def test_journal_state_roundtrip(journal):
    journal.set_state("x", {"a": 1})
    journal.set_state("x", {"a": 2})
    assert journal.get_state("x") == {"a": 2}
    assert journal.get_state("missing", 5) == 5
    assert datetime.now(IST)


async def test_deposit_alert_reaches_telegram(cm, paper, clock):
    from niftybot.notifier.telegram import FakeTransport, Notifier
    t = FakeTransport()
    cm.check()
    paper.deposit(5_000)
    clock.advance(60)
    cm.check()
    await cm.box.drain(Notifier(t, 111))
    assert t.sent == [(111, cm.box.history[-1])]
    assert t.sent[0][1].startswith("[PAPER] DEPOSIT DETECTED: ₹5,000")
