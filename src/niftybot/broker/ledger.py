"""Position and cash ledger shared by PaperBroker and BacktestBroker.

Cash semantics: equity and options move cash by the traded value (buy pays,
sell receives); futures move cash only by realised P&L. Charges come off cash.
"""

from __future__ import annotations

from dataclasses import dataclass

from niftybot.broker.base import Instrument, Position
from niftybot.config import Costs
from niftybot.risk.costs import order_charges


@dataclass
class FillEffect:
    charges: float
    cash_delta: float
    realised: float


class Ledger:
    def __init__(self, cash: float, costs: Costs):
        self.cash = cash
        self.costs = costs
        self.pos: dict[tuple[str, str], Position] = {}
        self.realised_total = 0.0
        self.charges_total = 0.0

    def apply_fill(self, inst: Instrument, product: str, side: str, qty: int,
                   price: float) -> FillEffect:
        key = (inst.symbol, product)
        p = self.pos.get(key) or Position(inst.symbol, 0, 0.0, product)
        signed = qty if side == "BUY" else -qty
        realised = 0.0
        if p.qty == 0 or (p.qty > 0) == (signed > 0):
            new_qty = p.qty + signed
            p.avg_price = (p.avg_price * abs(p.qty) + price * qty) / abs(new_qty)
            p.qty = new_qty
        else:
            closing = min(abs(p.qty), qty)
            direction = 1 if p.qty > 0 else -1
            realised = (price - p.avg_price) * closing * direction * inst.point_value
            p.qty += signed
            if p.qty == 0:
                p.avg_price = 0.0
            elif (p.qty > 0) != (direction > 0):  # flipped through zero
                p.avg_price = price
        self.pos[key] = p
        charges = order_charges(self.costs, inst.segment, product, side, qty, price)
        if inst.segment == "FUT":
            cash_delta = realised
        else:
            cash_delta = (-1 if side == "BUY" else 1) * qty * price * inst.point_value
        self.cash += cash_delta - charges
        self.realised_total += realised
        self.charges_total += charges
        return FillEffect(charges, cash_delta, realised)

    def positions(self) -> list[Position]:
        return [Position(p.symbol, p.qty, p.avg_price, p.product)
                for p in self.pos.values() if p.qty != 0]

    def used_margin(self, instruments: dict[str, Instrument], ltp: dict[str, float]) -> float:
        m = 0.0
        for p in self.pos.values():
            inst = instruments[p.symbol]
            if p.qty and inst.segment == "FUT":
                px = ltp.get(p.symbol, p.avg_price)
                m += abs(p.qty) * px * inst.point_value * inst.margin_rate
        return m
