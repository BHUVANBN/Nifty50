"""Risk Engine: every signal passes these checks in order; the first failure
rejects it with a logged reason (spec: risk — Risk Engine).

1. Reward:risk ≥ min_rr
2. Expected value > 0 after costs, using the shrunk win rate
   (and, for intraday, the lower of that and the Monte Carlo target-first rate;
   reject when P(stop first) > P(target first))
3. Halt/pause, entry window, loss limits, trades today, open positions
4. Sizing in whole lots on the risk budget (reject if 1 lot is too big),
   with the correlation cap counting correlated positions as one exposure
5. Margin ≤ available funds (intraday also ≤ intraday capital cap)
Plus: swing entries blocked while 1-week expected shortfall > max_week_es.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from niftybot.broker.base import Broker, Instrument
from niftybot.capital.manager import CapitalManager
from niftybot.clock import Clock
from niftybot.config import Settings
from niftybot.journal.repo import Journal
from niftybot.logging_setup import get_logger
from niftybot.risk.costs import round_trip_charges
from niftybot.risk.montecarlo import MCResult
from niftybot.runtime import BotState
from niftybot.strategy.base import Signal

log = get_logger("risk")


@dataclass
class Decision:
    approved: bool
    reason: str = ""
    qty: int = 0                 # units (lots × lot_size)
    lots: int = 0
    rr: float = 0.0
    ev: float = 0.0
    p_win: float = 0.0
    risk_rs: float = 0.0
    costs: float = 0.0
    risk_pct: float = 0.0
    mc: MCResult | None = None
    extra: dict = field(default_factory=dict)


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


class RiskEngine:
    def __init__(self, settings: Settings, broker: Broker, journal: Journal,
                 capital: CapitalManager, state: BotState, clock: Clock,
                 correlation: Callable[[str, str], float | None] = lambda a, b: None,
                 mc: Callable[[Signal], MCResult | None] = lambda s: None,
                 week_es: Callable[[], float] = lambda: 0.0,
                 oos_seed: Callable[[str], tuple[int, int]] = lambda s: (0, 0)):
        self.s = settings
        self.broker = broker
        self.j = journal
        self.cap = capital
        self.state = state
        self.clock = clock
        self.correlation = correlation
        self.mc = mc
        self.week_es = week_es
        self.oos_seed = oos_seed
        self.day_start_capital: float | None = None
        self.day_start_equity: float | None = None
        self.week_start_capital: float | None = None

    # -- helpers ----------------------------------------------------------------
    def start_of_day(self) -> None:
        cap = self.cap.tradable_capital()
        self.day_start_capital = cap
        self.day_start_equity = self.cap.equity()
        today = self.clock.now().date()
        stored = self.j.get_state("week_start_capital")
        if (self.week_start_capital is None or today.weekday() == 0
                or stored is None or stored[0] != week_start(today).isoformat()):
            self.week_start_capital = cap
            self.j.set_state("week_start_capital", [week_start(today).isoformat(), cap])
        else:
            self.week_start_capital = stored[1]

    def _base(self) -> float:
        if self.day_start_capital is None:
            self.start_of_day()
        return self.day_start_capital

    def shrunk_p_win(self, strategy: str) -> float:
        prior = self.s.win_rate_prior
        look = self.s.win_rate_lookback
        recent = self.j.closed_trades(strategy=strategy, limit=look)
        n = len(recent)
        w = sum(1 for t in recent if (t["net_pnl"] or 0) > 0)
        sw, st = self.oos_seed(strategy)
        if n < look and st > 0:
            take = min(look - n, st)
            w += sw * take / st
            n += take
        return (w + prior.wins) / (n + prior.trades)

    def day_pnl(self, sleeve: str | None, since: datetime) -> float:
        """Realised net since `since` plus open intraday mark-to-market (intraday
        trades open and close the same day, so entry is the right mark)."""
        pnl = self.j.realised_net_since(since, sleeve)
        for t in self.j.open_trades():
            if sleeve and t["sleeve"] != sleeve or t["product"] != "INTRADAY":
                continue
            px = self.broker.ltp(t["symbol"])
            if px is None or t["entry_price"] is None:
                continue
            inst = self.broker.instrument(t["symbol"])
            d = 1 if t["side"] == "BUY" else -1
            pnl += (px - t["entry_price"]) * d * t["qty"] * inst.point_value
        return pnl

    def _midnight(self, d: date) -> datetime:
        return datetime(d.year, d.month, d.day, tzinfo=self.clock.now().tzinfo)

    def loss_limit_breach(self) -> tuple[str, str] | None:
        """Returns (scope, reason) if any loss limit is hit; scope is day|week."""
        now = self.clock.now()
        base = self._base()
        today = self._midnight(now.date())
        wk = self._midnight(week_start(now.date()))
        if self.day_start_equity is not None:
            if self.cap.equity() - self.day_start_equity <= \
                    -self.s.portfolio_daily_loss_limit * base:
                return "day", "portfolio daily loss limit"
        elif self.day_pnl(None, today) <= -self.s.portfolio_daily_loss_limit * base:
            return "day", "portfolio daily loss limit"
        for name, sl in self.s.sleeves.items():
            if sl.kind != "intraday":
                continue
            # limits are fractions of tradable capital, the same base as risk per trade
            if self.day_pnl(name, today) <= -self.s.daily_loss_limit * base:
                return "day", f"{name} daily loss limit"
            wbase = self.week_start_capital or base
            if self.day_pnl(name, wk) <= -self.s.weekly_loss_limit * wbase:
                return "week", f"{name} weekly loss limit"
        return None

    def estimated_costs(self, sig: Signal, inst: Instrument, qty: int) -> float:
        seg = inst.segment
        c = round_trip_charges(self.s.costs, seg, sig.product, sig.side, qty, sig.entry,
                               sig.target)
        return c + 2 * inst.slippage * qty * inst.point_value

    # -- the checks -------------------------------------------------------------
    def evaluate(self, sig: Signal) -> Decision:
        d = self._evaluate(sig)
        log.info("risk_decision", strategy=sig.strategy, instrument=sig.instrument,
                 approved=d.approved, reason=d.reason, qty=d.qty)
        return d

    def _evaluate(self, sig: Signal) -> Decision:
        s = self.s
        sl = s.sleeves.get(sig.sleeve)
        if sl is None:
            return Decision(False, f"unknown sleeve {sig.sleeve}")
        try:
            inst = self.broker.instrument(sig.instrument)
        except KeyError:
            return Decision(False, f"unknown instrument {sig.instrument}")
        if inst.segment == "OPT" and sig.side == "SELL":
            return Decision(False, "naked option selling is not allowed")
        if inst.segment == "EQ" and sig.side == "SELL":
            return Decision(False, "no short selling in cash/delivery")
        risk_pts = sig.risk_points
        if risk_pts <= 0 or (sig.side == "BUY") != (sig.stop < sig.entry) \
                or (sig.side == "BUY") != (sig.target > sig.entry):
            return Decision(False, "stop/target on wrong side of entry")

        # 1. reward:risk
        rr = sig.reward_points / risk_pts
        if rr < s.min_rr - 1e-9:
            return Decision(False, f"R:R {rr:.2f} < {s.min_rr}", rr=rr)

        # tentative size (needed for rupee EV and costs; check 4 enforces it)
        capital = self.cap.tradable_capital()
        risk_frac = self.cap.risk_fraction(sig.sleeve)
        budget = capital * risk_frac
        per_lot = risk_pts * inst.point_value * inst.lot_size
        cluster_risk = self._correlated_open_risk(sig.instrument)
        lots = math.floor(max(0.0, budget - cluster_risk) / per_lot) if per_lot > 0 else 0
        lots_uncapped = math.floor(budget / per_lot) if per_lot > 0 else 0
        qty_for_ev = max(lots, lots_uncapped, 1) * inst.lot_size

        # 2. expected value (shrunk p_win; intraday also Monte Carlo)
        p_win = self.shrunk_p_win(sig.strategy)
        mc = None
        if sl.kind == "intraday":
            mc = self.mc(sig)
            if mc is not None:
                if mc.p_stop > mc.p_target:
                    return Decision(False, f"Monte Carlo: stop first {mc.p_stop:.0%} > "
                                    f"target first {mc.p_target:.0%}", rr=rr, mc=mc)
                p_win = min(p_win, mc.p_target)
        reward_rs = sig.reward_points * qty_for_ev * inst.point_value
        risk_rs_ev = risk_pts * qty_for_ev * inst.point_value
        costs = self.estimated_costs(sig, inst, qty_for_ev)
        ev = p_win * reward_rs - (1 - p_win) * risk_rs_ev - costs
        if ev <= 0:
            return Decision(False, f"EV {ev:,.0f} ≤ 0 (p_win {p_win:.2f}, costs {costs:,.0f})",
                            rr=rr, ev=ev, p_win=p_win, costs=costs, mc=mc)

        # 3. state, window, loss limits, counts
        if self.state.halted:
            return Decision(False, f"halted: {self.state.halt_reason}", rr=rr, ev=ev)
        if self.state.paused:
            return Decision(False, "paused by owner", rr=rr, ev=ev)
        now = self.clock.now()
        if sl.kind == "intraday" and not (s.schedule.entries_from <= now.time()
                                          <= s.schedule.entries_until):
            return Decision(False, "outside the entry window", rr=rr, ev=ev)
        breach = self.loss_limit_breach()
        if breach:
            return Decision(False, f"loss limit hit: {breach[1]}", rr=rr, ev=ev)
        open_trades = self.j.open_trades()
        if sl.kind == "intraday":
            today = self._midnight(now.date())
            if sl.max_trades_per_day is not None and \
                    self.j.trades_opened_since(today, sig.sleeve) >= sl.max_trades_per_day:
                return Decision(False, "max trades per day reached", rr=rr, ev=ev)
            n_intraday = sum(1 for t in open_trades if t["product"] == "INTRADAY")
            if n_intraday >= s.max_open_intraday_positions:
                return Decision(False, "an intraday position is already open", rr=rr, ev=ev)
        else:
            n_sleeve = sum(1 for t in open_trades if t["sleeve"] == sig.sleeve)
            if sl.max_positions is not None and n_sleeve >= sl.max_positions:
                return Decision(False, "max positions reached", rr=rr, ev=ev)
            if any(t["symbol"] == sig.instrument for t in open_trades):
                return Decision(False, "already holding this instrument (no averaging)",
                                rr=rr, ev=ev)
            es = self.week_es()
            if es > s.var.max_week_es:
                return Decision(False, f"1-week expected shortfall {es:.1%} > "
                                f"{s.var.max_week_es:.0%}", rr=rr, ev=ev)

        # 4. sizing
        if lots < 1:
            why = ("correlated exposure uses the risk budget" if cluster_risk > 0
                   else "1 lot exceeds the risk budget")
            return Decision(False, f"{why} (budget ₹{budget:,.0f}, 1 lot ₹{per_lot:,.0f})",
                            rr=rr, ev=ev)
        qty = lots * inst.lot_size
        risk_rs = risk_pts * qty * inst.point_value

        # 5. margin
        notional = sig.entry * qty * inst.point_value
        margin = notional * (inst.margin_rate if inst.segment == "FUT" else 1.0)
        available = self.broker.funds().available
        if margin > available:
            return Decision(False, f"margin ₹{margin:,.0f} > available ₹{available:,.0f}",
                            rr=rr, ev=ev)
        if sl.kind == "intraday" and margin > self.cap.sleeve_capital(sig.sleeve):
            return Decision(False, "intraday capital cap exceeded", rr=rr, ev=ev)
        if sl.kind == "swing":
            used = sum((t["entry_price"] or 0) * t["qty"] for t in open_trades
                       if t["product"] == "DELIVERY")
            if used + margin > self.cap.sleeve_capital(sig.sleeve):
                return Decision(False, "swing capital fully used", rr=rr, ev=ev)

        # final EV with the real quantity
        costs = self.estimated_costs(sig, inst, qty)
        ev = p_win * sig.reward_points * qty * inst.point_value - (1 - p_win) * risk_rs - costs
        if ev <= 0:
            return Decision(False, f"EV {ev:,.0f} ≤ 0 at size", rr=rr, ev=ev)
        return Decision(True, "", qty=qty, lots=lots, rr=rr, ev=ev, p_win=p_win,
                        risk_rs=risk_rs, costs=costs, risk_pct=risk_rs / capital, mc=mc)

    def _correlated_open_risk(self, symbol: str) -> float:
        total = 0.0
        for t in self.j.open_trades():
            if t["symbol"] == symbol:
                continue
            c = self.correlation(symbol, t["symbol"])
            if c is not None and c > self.s.correlation_cap:
                total += t["risk_rs"] or 0.0
        return total
