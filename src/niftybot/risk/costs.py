"""Trading-charge model (brokerage, STT, exchange, SEBI, GST, stamp, DP).

Rates come from config `costs` (VERIFY against Angel One's current rate card).
"""

from __future__ import annotations

from niftybot.config import Costs


def order_charges(c: Costs, segment: str, product: str, side: str, qty: int,
                  price: float) -> float:
    """Charges for one executed order of `qty` units at `price`."""
    value = abs(qty) * price
    if value <= 0:
        return 0.0
    if segment == "FUT":
        brokerage = c.brokerage_fno_per_order
        stt = c.stt_futures_sell * value if side == "SELL" else 0.0
        exch = c.exchange_txn_futures * value
        stamp = c.stamp_futures_buy * value if side == "BUY" else 0.0
        dp = 0.0
    elif segment == "OPT":
        brokerage = c.brokerage_fno_per_order
        stt = c.stt_options_sell_premium * value if side == "SELL" else 0.0
        exch = c.exchange_txn_options * value
        stamp = c.stamp_options_buy * value if side == "BUY" else 0.0
        dp = 0.0
    else:  # EQ delivery (ETFs and stocks)
        brokerage = min(c.brokerage_delivery_cap,
                        max(c.brokerage_delivery_min, c.brokerage_delivery_pct * value))
        stt = c.stt_delivery_each_side * value
        exch = c.exchange_txn_equity * value
        stamp = c.stamp_delivery_buy * value if side == "BUY" else 0.0
        dp = c.dp_charge_per_sell if side == "SELL" else 0.0
    sebi = c.sebi_fee * value
    gst = c.gst * (brokerage + exch + sebi)
    return round(brokerage + stt + exch + sebi + gst + stamp + dp, 2)


def round_trip_charges(c: Costs, segment: str, product: str, entry_side: str, qty: int,
                       entry: float, exit_: float) -> float:
    exit_side = "SELL" if entry_side == "BUY" else "BUY"
    return (order_charges(c, segment, product, entry_side, qty, entry)
            + order_charges(c, segment, product, exit_side, qty, exit_))
