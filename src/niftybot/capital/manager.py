"""Capital Manager: turns live funds into the risk budget and detects
deposits and withdrawals.

Detection runs only when the account is flat (no intraday positions or working
intraday orders), on the broker's net cash, never on available margin.
Expected cash = last flat cash + cash flow of fills since then − charges.
For intraday F&O round trips that cash flow is exactly the realised P&L; for
delivery buys/sells it is the traded value, so swing holdings do not look like
withdrawals. A gap larger than `deposit_threshold` is a deposit (+) or
withdrawal (−).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from niftybot.broker.base import Broker
from niftybot.clock import Clock
from niftybot.config import Settings
from niftybot.journal.repo import Journal
from niftybot.logging_setup import get_logger
from niftybot.notifier import templates as T

log = get_logger("capital")


@dataclass
class CashEvent:
    kind: str           # deposit | withdrawal | baseline
    amount: float
    balance: float
    expected: float


class CapitalManager:
    def __init__(self, settings: Settings, broker: Broker, journal: Journal, clock: Clock,
                 send: Callable[[str], None], is_paper: Callable[[], bool] = lambda: True,
                 risk_override: Callable[[str], float | None] = lambda s: None):
        self.s = settings
        self.broker = broker
        self.j = journal
        self.clock = clock
        self.send = send
        self.is_paper = is_paper
        self.risk_override = risk_override

    # -- budget -------------------------------------------------------------
    def tradable_capital(self) -> float:
        """Available funds × capital_usage. In paper mode the PaperBroker is
        seeded with `paper_capital` from config, so the same path applies."""
        return max(0.0, self.equity_base()) * self.s.capital_usage

    def equity_base(self) -> float:
        """Available funds plus delivery holdings at market (swing positions are
        capital the account owns, not margin)."""
        held = 0.0
        for p in self.broker.positions():
            if p.product == "DELIVERY" and p.qty > 0:
                inst = self.broker.instrument(p.symbol)
                px = self.broker.ltp(p.symbol) or p.avg_price
                held += p.qty * px * inst.point_value
        return self.broker.funds().available + held

    def equity(self) -> float:
        """Mark-to-market account value: cash + equity/option holdings at market +
        unrealised futures P&L."""
        eq = self.broker.funds().net_cash
        for p in self.broker.positions():
            inst = self.broker.instrument(p.symbol)
            px = self.broker.ltp(p.symbol) or p.avg_price
            if inst.segment == "FUT":
                eq += (px - p.avg_price) * p.qty * inst.point_value
            else:
                eq += px * p.qty * inst.point_value
        return eq

    def risk_fraction(self, sleeve: str) -> float:
        ov = self.risk_override(sleeve)
        base = self.s.sleeves[sleeve].risk_per_trade
        return min(base, ov) if ov is not None else base

    def risk_rupees(self, sleeve: str) -> float:
        return self.tradable_capital() * self.risk_fraction(sleeve)

    def sleeve_capital(self, sleeve: str) -> float:
        """Intraday sleeves together use at most `intraday_capital_cap` of capital."""
        cap = self.tradable_capital()
        if self.s.sleeves[sleeve].kind == "intraday":
            return cap * self.s.intraday_capital_cap
        return cap * (1 - self.s.intraday_capital_cap)

    # -- deposit / withdrawal detection ----------------------------------------
    def check(self, now: datetime | None = None) -> CashEvent | None:
        now = now or self.clock.now()
        if not self.broker.is_flat(intraday_only=True):
            log.info("capital_check_skipped_not_flat")
            return None
        cash = self.broker.funds().net_cash
        last = self.j.get_state("last_flat_cash")
        last_ts = self.j.get_state("last_flat_ts")
        if last is None:
            self.j.record_cash_event(now, "baseline", 0.0, cash)
            self._remember(cash, now)
            return CashEvent("baseline", 0.0, cash, cash)
        since = datetime.fromisoformat(last_ts) if last_ts else None
        flow, charges = self.j.cash_flow_since(since)
        expected = float(last) + flow - charges
        gap = round(cash - expected, 2)
        self._remember(cash, now)
        if abs(gap) <= self.s.deposit_threshold:
            return None
        kind = "deposit" if gap > 0 else "withdrawal"
        self.j.record_cash_event(now, kind, gap, cash)
        tradable = self.tradable_capital()
        top = self._top_sleeve()
        log.info("cash_event", kind=kind, amount=gap, balance=cash)
        self.send(T.cash_event(self.is_paper(), kind, gap, tradable,
                               tradable * self.risk_fraction(top)))
        return CashEvent(kind, gap, cash, expected)

    def _remember(self, cash: float, now: datetime) -> None:
        self.j.set_state("last_flat_cash", cash)
        self.j.set_state("last_flat_ts", now.isoformat())

    def _top_sleeve(self) -> str:
        return min(self.s.sleeves, key=lambda n: self.s.sleeves[n].risk_per_trade)
