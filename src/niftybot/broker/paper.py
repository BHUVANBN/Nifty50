"""PaperBroker: simulates fills against live (or replayed) ticks.

A limit order fills when its price is touched, with adverse slippage of the
instrument's `slippage` points. Fault injection hooks support integration tests:
partial fills, stop rejections and brokers that refuse stop orders.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import datetime

from niftybot.broker.base import (
    Broker,
    Fill,
    Funds,
    Instrument,
    Order,
    OrderRejected,
    Position,
    Throttle,
    Tick,
)
from niftybot.broker.ledger import Ledger
from niftybot.clock import Clock
from niftybot.config import Costs


class PaperBroker(Broker):
    def __init__(self, instruments: dict[str, Instrument], cash: float, costs: Costs,
                 clock: Clock, orders_per_second: float = 2,
                 supports_stop_orders: bool = True, throttle: Throttle | None = None):
        throttle = throttle or Throttle(orders_per_second, now=clock.monotonic,
                                        sleep=getattr(clock, "advance", None) or _sleep)
        super().__init__(orders_per_second, throttle)
        self.instruments = dict(instruments)
        self.clock = clock
        self.ledger = Ledger(cash, costs)
        self._orders: dict[str, Order] = {}
        self._working: dict[str, Order] = {}
        self._ltp: dict[str, float] = {}
        self._ids = itertools.count(1)
        self.supports_stop_orders = supports_stop_orders
        self.reject_next_stops = 0
        self.fill_cap: int | None = None          # max units filled per tick (partials)
        self.tick_listeners: list[Callable[[Tick], None]] = []
        self.logged_in = False
        self.order_log: list[tuple[datetime, str, str]] = []   # (ts, action, id)

    # -- session ------------------------------------------------------------
    def login(self, totp: str) -> bool:
        self.logged_in = len(totp) == 6 and totp.isdigit()
        return self.logged_in

    def deposit(self, amount: float) -> None:
        """Test/paper hook: simulate a deposit (negative = withdrawal)."""
        self.ledger.cash += amount

    # -- queries ------------------------------------------------------------
    def instrument(self, symbol: str) -> Instrument:
        return self.instruments[symbol]

    def ltp(self, symbol: str) -> float | None:
        return self._ltp.get(symbol)

    def funds(self) -> Funds:
        used = self.ledger.used_margin(self.instruments, self._ltp)
        return Funds(net_cash=round(self.ledger.cash, 2),
                     available=round(self.ledger.cash - used, 2), used_margin=used)

    def positions(self) -> list[Position]:
        return self.ledger.positions()

    def orders(self) -> list[Order]:
        return list(self._orders.values())

    def get_order(self, oid: str) -> Order:
        return self._orders[oid]

    def orders_by_ids(self, ids) -> list[Order]:
        return [self._orders[i] for i in ids if i in self._orders]

    def working_orders(self) -> list[Order]:
        return [o for o in self._working.values() if o.working]

    # -- order actions --------------------------------------------------------
    def _place(self, symbol, side, qty, order_type, price, trigger, product, tag) -> str:
        if symbol not in self.instruments:
            raise OrderRejected(f"unknown symbol {symbol}")
        oid = f"P{next(self._ids):06d}"
        o = Order(oid, symbol, side, qty, order_type, price, product, trigger=trigger,
                  tag=tag, placed_at=self.clock.now())
        if order_type == "SL_LIMIT":
            if not self.supports_stop_orders:
                o.status, o.reject_reason = "REJECTED", "stop orders not allowed for algos"
            elif self.reject_next_stops > 0:
                self.reject_next_stops -= 1
                o.status, o.reject_reason = "REJECTED", "simulated stop rejection"
            else:
                o.status = "TRIGGER_PENDING"
        self._orders[oid] = o
        if o.working:
            self._working[oid] = o
        self.order_log.append((self.clock.now(), "place", oid))
        return oid

    def _modify(self, order_id, price, trigger, qty) -> None:
        o = self._orders.get(order_id)
        if o is None or not o.working:
            raise OrderRejected(f"order {order_id} not modifiable")
        if price is not None:
            o.price = price
        if trigger is not None:
            o.trigger = trigger
        if qty is not None:
            if qty < o.filled_qty:
                raise OrderRejected("qty below filled")
            o.qty = qty
        self.order_log.append((self.clock.now(), "modify", order_id))

    def _cancel(self, order_id) -> None:
        o = self._orders.get(order_id)
        if o is None:
            raise OrderRejected(f"unknown order {order_id}")
        if o.working:
            o.status = "CANCELLED"
        self._working.pop(order_id, None)
        self.order_log.append((self.clock.now(), "cancel", order_id))

    # -- market simulation -----------------------------------------------------
    def subscribe(self, tokens: list[str], on_tick: Callable[[Tick], None]) -> None:
        self.tick_listeners.append(on_tick)

    def on_tick(self, tick: Tick) -> None:
        self._ltp[tick.symbol] = tick.ltp
        for o in list(self._working.values()):
            if o.symbol == tick.symbol and o.working:
                self._match(o, tick)
            if not o.working:
                self._working.pop(o.id, None)
        for cb in list(self.tick_listeners):
            cb(tick)

    def _match(self, o: Order, tick: Tick) -> None:
        px = tick.ltp
        inst = self.instruments[o.symbol]
        if o.status == "TRIGGER_PENDING":
            hit = px <= o.trigger if o.side == "SELL" else px >= o.trigger
            if not hit:
                return
            o.status = "OPEN"
        if o.side == "BUY":
            if px > o.price:
                return
            fill_px = min(o.price, px) + inst.slippage
        else:
            if px < o.price:
                return
            fill_px = max(o.price, px) - inst.slippage
        qty = o.remaining if self.fill_cap is None else min(o.remaining, self.fill_cap)
        eff = self.ledger.apply_fill(inst, o.product, o.side, qty, fill_px)
        o.avg_price = (o.avg_price * o.filled_qty + fill_px * qty) / (o.filled_qty + qty)
        o.filled_qty += qty
        o.fills.append(Fill(qty, fill_px, tick.ts, eff.charges, eff.cash_delta, eff.realised))
        if o.filled_qty >= o.qty:
            o.status = "FILLED"


def _sleep(seconds: float) -> None:
    import time
    time.sleep(seconds)
