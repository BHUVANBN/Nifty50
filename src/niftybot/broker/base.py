"""Abstract broker. Live (Angel), paper and backtest brokers share this interface.

Compliance is enforced here, before any order leaves the process:
limit / stop-limit orders only (no market, no IOC) and a global order throttle.
"""

from __future__ import annotations

import time as _time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

Side = Literal["BUY", "SELL"]
Product = Literal["INTRADAY", "DELIVERY"]
Segment = Literal["FUT", "OPT", "EQ"]


class BrokerError(Exception):
    """Network/transient error: may be retried."""


class OrderRejected(Exception):
    """Broker or compliance rejection: never retried."""


@dataclass(frozen=True)
class Instrument:
    symbol: str
    segment: Segment
    lot_size: int = 1
    tick_size: float = 0.05
    point_value: float = 1.0          # rupees per point per unit
    margin_rate: float = 1.0          # fraction of notional blocked (1.0 = full cash)
    slippage: float = 0.05            # simulated adverse slippage in price points
    token: str = ""


@dataclass
class Tick:
    symbol: str
    ts: datetime
    ltp: float
    volume: float = 0.0
    bid: float | None = None
    ask: float | None = None


@dataclass
class Fill:
    qty: int
    price: float
    ts: datetime
    charges: float = 0.0
    cash_delta: float = 0.0      # effect on the cash ledger, before charges
    realised: float = 0.0        # realised gross P&L from this fill


@dataclass
class Order:
    id: str
    symbol: str
    side: Side
    qty: int
    order_type: Literal["LIMIT", "SL_LIMIT"]
    price: float
    product: Product
    trigger: float | None = None
    status: Literal["OPEN", "TRIGGER_PENDING", "FILLED", "CANCELLED", "REJECTED"] = "OPEN"
    filled_qty: int = 0
    avg_price: float = 0.0
    tag: str = ""
    reject_reason: str = ""
    placed_at: datetime | None = None
    fills: list[Fill] = field(default_factory=list)

    @property
    def working(self) -> bool:
        return self.status in ("OPEN", "TRIGGER_PENDING")

    @property
    def remaining(self) -> int:
        return self.qty - self.filled_qty


@dataclass
class Position:
    symbol: str
    qty: int                 # signed units: + long, - short
    avg_price: float
    product: Product


@dataclass
class Funds:
    net_cash: float          # settled cash ledger (used for deposit detection)
    available: float         # cash minus blocked margin
    used_margin: float = 0.0


class Throttle:
    """At most `rate` orders per second (sliding window)."""

    def __init__(self, rate: float, now: Callable[[], float] = _time.monotonic,
                 sleep: Callable[[float], None] = _time.sleep):
        self.rate = rate
        self.window: deque[float] = deque()
        self._now = now
        self._sleep = sleep

    def acquire(self) -> None:
        cap = max(1, int(self.rate))
        while True:
            t = self._now()
            while self.window and t - self.window[0] >= 1.0:
                self.window.popleft()
            if len(self.window) < cap:
                self.window.append(t)
                return
            self._sleep(1.0 - (t - self.window[0]) + 1e-6)


def with_retry(fn: Callable, attempts: int = 4, base_delay: float = 0.5,
               sleep: Callable[[float], None] = _time.sleep):
    """Retry on BrokerError (network) only; OrderRejected propagates at once."""
    for i in range(attempts):
        try:
            return fn()
        except OrderRejected:
            raise
        except BrokerError:
            if i == attempts - 1:
                raise
            sleep(base_delay * 2**i)


class Broker(ABC):
    def __init__(self, orders_per_second: float, throttle: Throttle | None = None):
        self.throttle = throttle or Throttle(orders_per_second)

    # -- compliance gate: every order goes through here ---------------------
    def _check_order(self, order_type: str, price: float | None, qty: int) -> None:
        if order_type not in ("LIMIT", "SL_LIMIT"):
            raise OrderRejected(f"order type {order_type} prohibited: limit orders only")
        if price is None or price <= 0:
            raise OrderRejected("limit price required")
        if qty <= 0:
            raise OrderRejected("quantity must be positive")

    def place_limit(self, symbol: str, side: Side, qty: int, price: float,
                    product: Product, tag: str = "") -> str:
        self._check_order("LIMIT", price, qty)
        self.throttle.acquire()
        return self._place(symbol, side, qty, "LIMIT", price, None, product, tag)

    def place_stop(self, symbol: str, side: Side, qty: int, trigger: float, limit: float,
                   product: Product, tag: str = "") -> str:
        self._check_order("SL_LIMIT", limit, qty)
        if side == "SELL" and limit > trigger or side == "BUY" and limit < trigger:
            raise OrderRejected("stop limit must sit beyond the trigger")
        self.throttle.acquire()
        return self._place(symbol, side, qty, "SL_LIMIT", limit, trigger, product, tag)

    def modify(self, order_id: str, price: float | None = None,
               trigger: float | None = None, qty: int | None = None) -> None:
        self.throttle.acquire()
        self._modify(order_id, price, trigger, qty)

    def cancel(self, order_id: str) -> None:
        self.throttle.acquire()
        self._cancel(order_id)

    @abstractmethod
    def _place(self, symbol, side, qty, order_type, price, trigger, product, tag) -> str: ...
    @abstractmethod
    def _modify(self, order_id, price, trigger, qty) -> None: ...
    @abstractmethod
    def _cancel(self, order_id) -> None: ...
    @abstractmethod
    def login(self, totp: str) -> bool: ...
    @abstractmethod
    def funds(self) -> Funds: ...
    @abstractmethod
    def positions(self) -> list[Position]: ...
    @abstractmethod
    def orders(self) -> list[Order]: ...
    @abstractmethod
    def instrument(self, symbol: str) -> Instrument: ...
    @abstractmethod
    def ltp(self, symbol: str) -> float | None: ...

    def history(self, symbol: str, interval: str, start: datetime, end: datetime):
        raise NotImplementedError

    def subscribe(self, tokens: list[str], on_tick: Callable[[Tick], None]) -> None:
        raise NotImplementedError

    def working_orders(self) -> list[Order]:
        return [o for o in self.orders() if o.working]

    def orders_by_ids(self, ids) -> list[Order]:
        want = set(ids)
        return [o for o in self.orders() if o.id in want]

    def is_flat(self, intraday_only: bool = True) -> bool:
        """Flat = no open positions and no working orders. With intraday_only,
        delivery holdings and their GTT stops do not count (they sit for weeks)."""
        def counts(product: str) -> bool:
            return not intraday_only or product == "INTRADAY"
        if any(p.qty and counts(p.product) for p in self.positions()):
            return False
        return not any(counts(o.product) for o in self.working_orders())
