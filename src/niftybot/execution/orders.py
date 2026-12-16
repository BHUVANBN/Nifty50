"""Order lifecycle (spec: execution).

1. Entry limit at the signal price; cancel after `entry_timeout_sec` or if price
   runs `entry_runaway_r` R past it.
2. On every (partial) fill, a stop-loss-limit for the filled quantity, limit
   `stop_limit_buffer_pct` beyond the trigger. The watchdog (run every second)
   exits with an aggressive limit if price trades through the trigger and the
   stop is still open after `stop_watchdog_sec`, or if the stop is rejected.
   If the broker accepts no stop orders from algos, the watchdog IS the stop.
3. Targets and trailing by modifying the stop.
4. At square-off time cancel intraday orders and close intraday positions with
   limits priced through the market, re-pricing every `square_off_retry_sec`.
5. Reconcile broker positions with the journal; any mismatch → kill switch.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from niftybot.broker.base import Broker, Instrument, Order, OrderRejected
from niftybot.clock import Clock
from niftybot.config import Settings
from niftybot.journal.repo import Journal
from niftybot.logging_setup import get_logger
from niftybot.notifier import templates as T
from niftybot.risk.engine import Decision, RiskEngine
from niftybot.strategy.base import Signal

log = get_logger("execution")


def round_tick(px: float, tick: float, up: bool) -> float:
    import math
    n = px / tick
    n = math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)
    return round(n * tick, 10)


@dataclass
class ManagedTrade:
    sig: Signal
    dec: Decision
    inst: Instrument
    signal_id: int
    entry_oid: str
    entry_row: int
    placed_at: datetime
    trade_id: int | None = None
    stop_oid: str | None = None
    stop_row: int | None = None
    stop_qty: int = 0
    stop_trigger: float = 0.0
    watchdog_only: bool = False
    breach_since: datetime | None = None
    exit_oids: list[str] = field(default_factory=list)
    exit_rows: dict[str, int] = field(default_factory=dict)
    exit_placed: dict[str, datetime] = field(default_factory=dict)
    exit_reason: str | None = None
    closing: bool = False             # full exit in progress
    partial_done: bool = False
    best: float | None = None
    entry_filled: int = 0
    exit_filled: int = 0
    seen: dict[str, int] = field(default_factory=dict)   # order id -> fills journaled
    rows: dict[str, int] = field(default_factory=dict)   # order id -> journal row
    status_seen: dict[str, str] = field(default_factory=dict)
    alerted_open: bool = False
    done: bool = False
    adopted: bool = False

    @property
    def open_qty(self) -> int:
        return self.entry_filled - self.exit_filled

    @property
    def is_long(self) -> bool:
        return self.sig.side == "BUY"

    @property
    def exit_side(self) -> str:
        return "SELL" if self.is_long else "BUY"

    @property
    def r_points(self) -> float:
        return abs(self.sig.entry - self.sig.stop)


class ExecutionEngine:
    def __init__(self, settings: Settings, broker: Broker, journal: Journal, risk: RiskEngine,
                 clock: Clock, send: Callable[[str], None], is_paper: Callable[[], bool],
                 on_kill: Callable[[str, str | None], None] | None = None):
        self.s = settings
        self.x = settings.execution
        self.broker = broker
        self.j = journal
        self.risk = risk
        self.clock = clock
        self.send = send
        self.is_paper = is_paper
        self.on_kill = on_kill or (lambda reason, scope: None)
        self.trades: list[ManagedTrade] = []
        self.orphan_exits: dict[str, tuple[datetime, str]] = {}   # oid -> (placed, symbol)
        self.squaring_off_date = None
        self.last_reconcile: datetime | None = None
        self.killed = False

    # -- signals ----------------------------------------------------------------
    def handle_signal(self, sig: Signal) -> ManagedTrade | None:
        now = self.clock.now()
        dec = self.risk.evaluate(sig)
        sid = self.j.record_signal(now, sig, dec.rr, dec.ev, dec.approved,
                                   None if dec.approved else dec.reason, self.is_paper())
        if not dec.approved:
            self.send(T.signal_rejected(self.is_paper(), sig.strategy, sig.instrument,
                                        dec.reason))
            return None
        inst = self.broker.instrument(sig.instrument)
        try:
            oid = self.broker.place_limit(sig.instrument, sig.side, dec.qty, sig.entry,
                                          sig.product, tag=sig.strategy)
        except OrderRejected as e:
            self.send(T.alert(self.is_paper(), f"entry order rejected: {e}"))
            return None
        row = self.j.record_order(signal_id=sid, trade_id=None, broker_order_id=oid,
                                  kind="entry", symbol=sig.instrument, side=sig.side,
                                  qty=dec.qty, limit_price=sig.entry, trigger_price=None,
                                  status="OPEN", ts=now)
        mt = ManagedTrade(sig, dec, inst, sid, oid, row, now)
        mt.rows[oid] = row
        self.trades.append(mt)
        return mt

    # -- main loop (call on every tick and at least every second) --------------------
    def process(self) -> None:
        now = self.clock.now()
        live = [mt for mt in self.trades if not mt.done]
        ids = [oid for mt in live for oid in mt.rows] + list(self.orphan_exits)
        orders = {o.id: o for o in self.broker.orders_by_ids(ids)} if ids else {}
        for mt in live:
            self._sync_fills(mt, orders, now)
            self._manage_entry(mt, orders, now)
            self._protect(mt, orders, now)
            self._watchdog(mt, orders, now)
            self._targets(mt, orders, now)
            self._reprice_exits(mt, orders, now)
            self._maybe_close(mt, orders, now)
        self._reprice_orphans(orders, now)
        closed_now = any(mt.done for mt in live)
        if closed_now:
            self.trades = [mt for mt in self.trades if not mt.done]
        if now.time() >= self.s.schedule.square_off and self.squaring_off_date != now.date():
            self.square_off()
        if self.last_reconcile is None or (now - self.last_reconcile).total_seconds() >= 60:
            self.reconcile()
        if not self.killed and (live or closed_now):
            breach = self.risk.loss_limit_breach()
            if breach:
                self.on_kill(f"loss limit hit: {breach[1]}", breach[0])

    # -- pieces ---------------------------------------------------------------------
    def _journal_order(self, mt: ManagedTrade, oid: str, kind: str, side: str, qty: int,
                       price: float, trigger: float | None, now: datetime) -> int:
        row = self.j.record_order(signal_id=mt.signal_id, trade_id=mt.trade_id,
                                  broker_order_id=oid, kind=kind, symbol=mt.sig.instrument,
                                  side=side, qty=qty, limit_price=price,
                                  trigger_price=trigger, status="OPEN", ts=now)
        mt.rows[oid] = row
        return row

    def _sync_fills(self, mt: ManagedTrade, orders: dict[str, Order], now: datetime) -> None:
        for oid, row in list(mt.rows.items()):
            o = orders.get(oid)
            if o is None:
                continue
            seen = mt.seen.get(oid, 0)
            for f in o.fills[seen:]:
                self.j.record_fill(row, f.qty, f.price, f.charges, f.cash_delta, f.ts)
                if oid == mt.entry_oid:
                    if mt.trade_id is None:
                        mt.trade_id = self.j.open_trade(
                            signal_id=mt.signal_id, strategy=mt.sig.strategy,
                            sleeve=mt.sig.sleeve, symbol=mt.sig.instrument,
                            side=mt.sig.side, product=mt.sig.product, qty=0,
                            entry_price=f.price, stop_price=mt.sig.stop, risk_rs=0.0,
                            opened_at=f.ts, paper=self.is_paper())
                    mt.entry_filled += f.qty
                    risk_rs = mt.r_points * mt.entry_filled * mt.inst.point_value
                    self.j.update_trade(mt.trade_id, qty=mt.entry_filled,
                                        entry_price=o.avg_price, risk_rs=risk_rs)
                else:
                    mt.exit_filled += f.qty
            changed = len(o.fills) != seen or mt.status_seen.get(oid) != o.status
            mt.seen[oid] = len(o.fills)
            if not changed:
                continue
            mt.status_seen[oid] = o.status
            if mt.trade_id is not None:
                self.j.update_order(row, now, status=o.status, trade_id=mt.trade_id)
            else:
                self.j.update_order(row, now, status=o.status)

    def _manage_entry(self, mt: ManagedTrade, orders: dict[str, Order], now: datetime) -> None:
        o = orders.get(mt.entry_oid)
        if o is None or not o.working:
            if o is not None and not mt.alerted_open and mt.entry_filled > 0:
                self._trade_alert(mt, o)
            return
        ltp = self.broker.ltp(mt.sig.instrument)
        age = (now - mt.placed_at).total_seconds()
        runaway = False
        if ltp is not None:
            lim = self.x.entry_runaway_r * mt.r_points
            runaway = ltp >= mt.sig.entry + lim if mt.is_long else ltp <= mt.sig.entry - lim
        timeout = (self.x.delivery_entry_timeout_sec if mt.sig.product == "DELIVERY"
                   else self.x.entry_timeout_sec)
        if age >= timeout or runaway:
            self._cancel(o.id)
            why = "timeout" if age >= timeout else "price ran away"
            log.info("entry_cancelled", oid=o.id, why=why, filled=o.filled_qty)
            if mt.entry_filled > 0 and not mt.alerted_open:
                self._trade_alert(mt, o)

    def _trade_alert(self, mt: ManagedTrade, o: Order) -> None:
        mt.alerted_open = True
        d = mt.dec
        mc = d.mc
        self.send(T.trade_placed(T.TradeAlert(
            paper=self.is_paper(), instrument=mt.sig.instrument, strategy=mt.sig.strategy,
            strategy_note=mt.sig.note, side=mt.sig.side, qty=o.qty, filled=o.filled_qty,
            entry=mt.sig.entry, stop=mt.sig.stop, target=mt.sig.target,
            point_value=mt.inst.point_value, rr=d.rr, risk_pct=d.risk_pct, ev=d.ev,
            p_win=d.p_win, costs=d.costs, order_id=o.id,
            mc_target=mc.p_target if mc else None, mc_stop=mc.p_stop if mc else None,
            mc_open=mc.p_open if mc else None)))

    def _stop_prices(self, mt: ManagedTrade, trigger: float) -> float:
        buf = self.x.stop_limit_buffer_pct
        tick = mt.inst.tick_size
        if mt.is_long:
            return round_tick(trigger * (1 - buf), tick, up=False)
        return round_tick(trigger * (1 + buf), tick, up=True)

    def _protect(self, mt: ManagedTrade, orders: dict[str, Order], now: datetime) -> None:
        if mt.closing or mt.watchdog_only:
            return
        need = mt.open_qty
        if need <= 0:
            return
        stop = orders.get(mt.stop_oid) if mt.stop_oid else None
        if stop is not None and stop.status == "REJECTED":
            self._stop_failed(mt, now, f"stop rejected: {stop.reject_reason}")
            return
        if stop is not None and stop.working and mt.stop_qty == need:
            return
        trigger = mt.stop_trigger or mt.sig.stop
        if not self.x.broker_supports_stop_orders:
            mt.watchdog_only = True
            mt.stop_trigger = trigger
            mt.stop_qty = need
            return
        try:
            if stop is not None and stop.working:
                self.broker.modify(stop.id, qty=stop.filled_qty + need)
                mt.stop_qty = need
                return
            oid = self.broker.place_stop(mt.sig.instrument, mt.exit_side, need, trigger,
                                         self._stop_prices(mt, trigger), mt.sig.product,
                                         tag="stop")
        except OrderRejected as e:
            self._stop_failed(mt, now, f"stop not placed: {e}")
            return
        mt.stop_oid, mt.stop_qty, mt.stop_trigger = oid, need, trigger
        mt.stop_row = self._journal_order(mt, oid, "stop", mt.exit_side, need,
                                          self._stop_prices(mt, trigger), trigger, now)
        placed = self.broker.orders()
        st = next((o for o in placed if o.id == oid), None)
        if st is not None and st.status == "REJECTED":
            self._stop_failed(mt, now, f"stop rejected: {st.reject_reason}")

    def _stop_failed(self, mt: ManagedTrade, now: datetime, why: str) -> None:
        self.send(T.alert(self.is_paper(), f"{mt.sig.instrument}: {why} — exiting now"))
        self._exit_all(mt, "stop", now)

    def _breached(self, mt: ManagedTrade, ltp: float) -> bool:
        return ltp <= mt.stop_trigger if mt.is_long else ltp >= mt.stop_trigger

    def _watchdog(self, mt: ManagedTrade, orders: dict[str, Order], now: datetime) -> None:
        if mt.closing or mt.open_qty <= 0:
            return
        ltp = self.broker.ltp(mt.sig.instrument)
        if ltp is None or not mt.stop_trigger:
            return
        if not self._breached(mt, ltp):
            return
        reason = "trail" if mt.stop_trigger != mt.sig.stop else "stop"
        if mt.watchdog_only:
            self._exit_all(mt, reason, now)
            return
        if mt.breach_since is None:
            mt.breach_since = now
            return
        stop = orders.get(mt.stop_oid) if mt.stop_oid else None
        if (now - mt.breach_since).total_seconds() >= self.x.stop_watchdog_sec and \
                (stop is None or stop.working):
            self.send(T.alert(self.is_paper(), f"{mt.sig.instrument}: stop open "
                              f"{self.x.stop_watchdog_sec:.0f}s after trigger — exiting"))
            self._exit_all(mt, reason, now)

    def _targets(self, mt: ManagedTrade, orders: dict[str, Order], now: datetime) -> None:
        if mt.closing or mt.open_qty <= 0 or mt.sig.product == "DELIVERY":
            return
        ltp = self.broker.ltp(mt.sig.instrument)
        if ltp is None:
            return
        fav = (lambda a, b: a >= b) if mt.is_long else (lambda a, b: a <= b)
        if mt.best is None or fav(ltp, mt.best):
            mt.best = ltp
        r = mt.r_points
        d = 1 if mt.is_long else -1
        if mt.sig.partial_at_r and not mt.partial_done:
            level = mt.sig.entry + d * mt.sig.partial_at_r * r
            if fav(ltp, level):
                half = mt.open_qty // 2 // mt.inst.lot_size * mt.inst.lot_size
                mt.partial_done = True
                if half > 0:
                    rest = mt.open_qty - half
                    self._move_stop(mt, orders, mt.sig.entry, rest, now)   # breakeven
                    self._place_exit(mt, half, "target", now)
                else:
                    self._move_stop(mt, orders, mt.sig.entry, mt.open_qty, now)
            return
        if mt.sig.partial_at_r and mt.partial_done and mt.sig.trail_dist:
            new = mt.best - d * mt.sig.trail_dist
            if (new > mt.stop_trigger) if mt.is_long else (new < mt.stop_trigger):
                self._move_stop(mt, orders, round_tick(new, mt.inst.tick_size, not mt.is_long),
                                None, now)
            return
        if not mt.sig.partial_at_r and fav(ltp, mt.sig.target):
            self._exit_all(mt, "target", now)

    def _move_stop(self, mt: ManagedTrade, orders, trigger: float, qty: int | None,
                   now: datetime) -> None:
        mt.stop_trigger = trigger
        mt.breach_since = None
        if qty is not None:
            mt.stop_qty = qty
        if mt.watchdog_only or not mt.stop_oid:
            return
        stop = orders.get(mt.stop_oid)
        if stop is None or not stop.working:
            return
        try:
            self.broker.modify(stop.id, price=self._stop_prices(mt, trigger), trigger=trigger,
                               qty=(stop.filled_qty + qty) if qty is not None else None)
        except OrderRejected as e:
            self._stop_failed(mt, now, f"stop modify failed: {e}")

    def _aggressive(self, mt_inst: Instrument, side: str, ltp: float) -> float:
        a = self.x.exit_aggression_pct
        if side == "SELL":
            return round_tick(ltp * (1 - a), mt_inst.tick_size, up=False)
        return round_tick(ltp * (1 + a), mt_inst.tick_size, up=True)

    def _place_exit(self, mt: ManagedTrade, qty: int, reason: str, now: datetime) -> None:
        ltp = self.broker.ltp(mt.sig.instrument) or mt.sig.stop
        px = self._aggressive(mt.inst, mt.exit_side, ltp)
        try:
            oid = self.broker.place_limit(mt.sig.instrument, mt.exit_side, qty, px,
                                          mt.sig.product, tag=f"exit:{reason}")
        except OrderRejected as e:
            self.send(T.alert(self.is_paper(), f"{mt.sig.instrument}: exit rejected: {e}"))
            return
        mt.exit_oids.append(oid)
        mt.exit_placed[oid] = now
        self._journal_order(mt, oid, "target" if reason == "target" else "exit",
                            mt.exit_side, qty, px, None, now)
        if mt.exit_reason is None or reason != "target":
            mt.exit_reason = reason

    def _exit_all(self, mt: ManagedTrade, reason: str, now: datetime) -> None:
        """Cancel the stop and any exits, then exit the whole open quantity."""
        if mt.done:
            return
        orders = {o.id: o for o in self.broker.orders()}
        # cancel a working entry so no new quantity arrives
        e = orders.get(mt.entry_oid)
        if e is not None and e.working:
            self._cancel(e.id)
        if mt.stop_oid:
            st = orders.get(mt.stop_oid)
            if st is not None and st.working:
                self._cancel(st.id)
        for oid in mt.exit_oids:
            o = orders.get(oid)
            if o is not None and o.working:
                self._cancel(oid)
        self._sync_fills(mt, {o.id: o for o in self.broker.orders()}, now)
        mt.closing = True
        mt.exit_reason = reason
        if mt.open_qty > 0:
            self._place_exit(mt, mt.open_qty, reason, now)
            mt.exit_reason = reason

    def _reprice_exits(self, mt: ManagedTrade, orders, now: datetime) -> None:
        for oid in list(mt.exit_oids):
            o = orders.get(oid)
            if o is None or not o.working:
                continue
            age = (now - mt.exit_placed[oid]).total_seconds()
            if age >= self.x.square_off_retry_sec:
                self._cancel(oid)
                self._sync_fills(mt, {x.id: x for x in self.broker.orders()}, now)
                if o.remaining > 0:
                    reason = mt.exit_reason or "exit"
                    self._place_exit(mt, o.remaining, reason, now)
                    mt.exit_reason = reason

    def _maybe_close(self, mt: ManagedTrade, orders, now: datetime) -> None:
        entry = orders.get(mt.entry_oid)
        entry_done = entry is None or not entry.working
        if mt.entry_filled == 0:
            if entry_done:
                mt.done = True
            return
        if mt.open_qty > 0 or not entry_done:
            return
        # flat: cancel leftovers and close the trade
        for oid in [mt.stop_oid, *mt.exit_oids]:
            o = orders.get(oid) if oid else None
            if o is not None and o.working:
                self._cancel(oid)
        fills = []
        for oid in mt.rows:
            o = orders.get(oid)
            if o is not None:
                fills += [(o.side, f) for f in o.fills]
        pv = mt.inst.point_value
        gross = sum((f.price if side == "SELL" else -f.price) * f.qty for side, f in fills) * pv
        charges = sum(f.charges for _, f in fills)
        exit_fills = [(s, f) for s, f in fills if s == mt.exit_side]
        exit_px = (sum(f.price * f.qty for _, f in exit_fills)
                   / max(1, sum(f.qty for _, f in exit_fills)))
        stop = orders.get(mt.stop_oid) if mt.stop_oid else None
        if mt.closing:
            reason = mt.exit_reason or "exit"
        elif stop is not None and stop.filled_qty:
            reason = "trail" if mt.stop_trigger != mt.sig.stop else "stop"
        else:
            reason = mt.exit_reason or "exit"
        self.j.close_trade(mt.trade_id, exit_price=exit_px, exit_reason=reason,
                           gross_pnl=gross, charges=charges, closed_at=now)
        t = self.j.trade(mt.trade_id)
        mt.done = True
        self.send(T.exit_msg(self.is_paper(), mt.sig.instrument, t["net_pnl"],
                             t["r_multiple"] or 0.0, reason))

    def _cancel(self, oid: str) -> None:
        try:
            self.broker.cancel(oid)
        except OrderRejected as e:
            log.warning("cancel_failed", oid=oid, error=str(e))

    # -- square-off, kill, reconcile ----------------------------------------------------
    def active(self) -> list[ManagedTrade]:
        return [mt for mt in self.trades if not mt.done]

    def square_off(self) -> None:
        now = self.clock.now()
        self.squaring_off_date = now.date()
        log.info("square_off")
        for mt in self.active():
            if mt.sig.product == "INTRADAY":
                self._exit_all(mt, "time", now)
        self._flatten_orphans(now, intraday_only=True, reason="time")

    def flatten_all(self, reason: str) -> None:
        """Kill-switch routine: cancel every open order, close every position."""
        now = self.clock.now()
        self.killed = True
        for o in self.broker.working_orders():
            self._cancel(o.id)
        for mt in self.active():
            self._exit_all(mt, reason, now)
        self._flatten_orphans(now, intraday_only=False, reason=reason)

    def _managed_qty(self) -> dict[tuple[str, str], int]:
        exp: dict[tuple[str, str], int] = {}
        for mt in self.trades:
            if mt.entry_filled == 0 or (mt.done and mt.open_qty == 0):
                continue
            k = (mt.sig.instrument, mt.sig.product)
            exp[k] = exp.get(k, 0) + (mt.open_qty if mt.is_long else -mt.open_qty)
        return exp

    def _flatten_orphans(self, now, intraday_only: bool, reason: str) -> None:
        managed = self._managed_qty()
        working = {(o.symbol, o.side) for o in self.broker.working_orders()
                   if o.id in self.orphan_exits}
        for p in self.broker.positions():
            if intraday_only and p.product != "INTRADAY":
                continue
            extra = p.qty - managed.get((p.symbol, p.product), 0)
            if extra == 0:
                continue
            side = "SELL" if extra > 0 else "BUY"
            if (p.symbol, side) in working:
                continue
            ltp = self.broker.ltp(p.symbol) or p.avg_price
            inst = self.broker.instrument(p.symbol)
            px = self._aggressive(inst, side, ltp)
            try:
                oid = self.broker.place_limit(p.symbol, side, abs(extra), px, p.product,
                                              tag=f"flatten:{reason}")
                self.orphan_exits[oid] = (now, p.symbol)
            except OrderRejected as e:
                self.send(T.alert(self.is_paper(), f"flatten {p.symbol} rejected: {e}"))

    def _reprice_orphans(self, orders, now) -> None:
        for oid, (placed, sym) in list(self.orphan_exits.items()):
            o = orders.get(oid)
            if o is None or not o.working:
                if o is not None and not o.working:
                    self.orphan_exits.pop(oid, None)
                continue
            if (now - placed).total_seconds() >= self.x.square_off_retry_sec:
                self._cancel(oid)
                self.orphan_exits.pop(oid, None)
                ltp = self.broker.ltp(sym) or o.price
                inst = self.broker.instrument(sym)
                try:
                    nid = self.broker.place_limit(sym, o.side, o.remaining,
                                                  self._aggressive(inst, o.side, ltp),
                                                  o.product, tag="flatten:retry")
                    self.orphan_exits[nid] = (now, sym)
                except OrderRejected as e:
                    self.send(T.alert(self.is_paper(), f"flatten {sym} rejected: {e}"))

    def reconcile(self) -> list[str]:
        """Broker positions vs managed/journal positions. Mismatch → kill switch."""
        now = self.clock.now()
        self.last_reconcile = now
        managed = self._managed_qty()
        broker = {(p.symbol, p.product): p.qty for p in self.broker.positions() if p.qty}
        # quantities being flattened by orphan exits are expected to be in flux
        flux = {sym for _, sym in self.orphan_exits.values()}
        problems = []
        for k in set(managed) | set(broker):
            if k[0] in flux:
                continue
            if managed.get(k, 0) != broker.get(k, 0):
                problems.append(f"{k[0]}/{k[1]} broker {broker.get(k, 0)} "
                                f"vs journal {managed.get(k, 0)}")
        if problems and not self.killed:
            msg = "reconciliation mismatch: " + "; ".join(problems)
            self.send(T.alert(self.is_paper(), msg))
            self.on_kill(msg, None)
        return problems

    # -- crash restart -------------------------------------------------------------------
    def recover(self) -> list[str]:
        """On start: adopt open journal trades whose stop is confirmed at the broker;
        flatten every position whose stop cannot be confirmed."""
        now = self.clock.now()
        orders = {o.id: o for o in self.broker.orders()}
        positions = {(p.symbol, p.product): p for p in self.broker.positions() if p.qty}
        flattened = []
        adopted_keys = set()
        for t in self.j.open_trades():
            k = (t["symbol"], t["product"])
            pos = positions.get(k)
            rows = self.j.orders_for_trade(t["id"])
            stop_row = next((r for r in rows if r["kind"] == "stop"
                             and orders.get(r["broker_order_id"])
                             and orders[r["broker_order_id"]].working), None)
            exp = t["qty"] if t["side"] == "BUY" else -t["qty"]
            if pos is not None and stop_row is not None and pos.qty == exp \
                    and orders[stop_row["broker_order_id"]].remaining >= abs(pos.qty):
                inst = self.broker.instrument(t["symbol"])
                sig = Signal(t["strategy"], t["symbol"], t["side"], t["entry_price"],
                             t["stop_price"], t["entry_price"], 0.5, "recovered",
                             t["product"], t["sleeve"])
                so = orders[stop_row["broker_order_id"]]
                mt = ManagedTrade(sig, Decision(True, qty=t["qty"]), inst, t["signal_id"],
                                  entry_oid="", entry_row=0, placed_at=now,
                                  trade_id=t["id"], stop_oid=so.id, stop_row=stop_row["id"],
                                  stop_qty=so.remaining, stop_trigger=so.trigger,
                                  entry_filled=t["qty"], alerted_open=True, adopted=True)
                mt.rows[so.id] = stop_row["id"]
                mt.seen[so.id] = len(so.fills)
                self.trades.append(mt)
                adopted_keys.add(k)
        for k, p in positions.items():
            if k in adopted_keys:
                continue
            flattened.append(f"{p.symbol} {p.qty}")
        if flattened:
            self.send(T.alert(self.is_paper(), "restart: stop not confirmed, flattening "
                              + ", ".join(flattened)))
            for o in self.broker.working_orders():
                if (o.symbol, o.product) not in adopted_keys:
                    self._cancel(o.id)
            # close journal trades that we cannot manage
            for t in self.j.open_trades():
                if (t["symbol"], t["product"]) not in adopted_keys:
                    self.j.close_trade(t["id"], exit_price=None, exit_reason="restart_flatten",
                                       gross_pnl=0.0, charges=0.0, closed_at=now)
            self._flatten_orphans(now, intraday_only=False, reason="restart")
        self.last_reconcile = now
        return flattened


# -- delivery (swing) helpers: GTT stops ------------------------------------------------
def ensure_delivery_stops(engine: ExecutionEngine) -> list[str]:
    """Morning check: every delivery holding has its stop (a GTT at Angel One);
    re-create any that is missing. Returns symbols whose stop was re-created."""
    now = engine.clock.now()
    orders = {o.id: o for o in engine.broker.orders()}
    fixed = []
    for mt in engine.active():
        if mt.sig.product != "DELIVERY" or mt.open_qty <= 0 or mt.watchdog_only:
            continue
        st = orders.get(mt.stop_oid) if mt.stop_oid else None
        if st is not None and st.working:
            continue
        mt.stop_oid = None
        engine._protect(mt, orders, now)
        fixed.append(mt.sig.instrument)
    if fixed:
        engine.send(T.alert(engine.is_paper(), "re-created missing GTT stop: " + ", ".join(fixed)))
    return fixed


def move_stop(engine: ExecutionEngine, symbol: str, trigger: float) -> bool:
    """Raise (never lower) a long position's stop, e.g. after the daily swing run."""
    orders = {o.id: o for o in engine.broker.orders()}
    for mt in engine.active():
        if mt.sig.instrument == symbol and mt.open_qty > 0:
            better = trigger > mt.stop_trigger if mt.is_long else trigger < mt.stop_trigger
            if better:
                engine._move_stop(mt, orders, trigger, None, engine.clock.now())
                return True
    return False


def exit_position(engine: ExecutionEngine, symbol: str, reason: str) -> bool:
    for mt in engine.active():
        if mt.sig.instrument == symbol and mt.open_qty > 0:
            engine._exit_all(mt, reason, engine.clock.now())
            return True
    return False
