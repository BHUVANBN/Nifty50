"""Wires the modules. `build_app` is used by the service and by integration tests."""

from __future__ import annotations

from dataclasses import dataclass

from niftybot.broker.base import Broker, Instrument
from niftybot.broker.paper import PaperBroker
from niftybot.capital.manager import CapitalManager
from niftybot.clock import Clock
from niftybot.config import Settings
from niftybot.execution.orders import ExecutionEngine
from niftybot.journal.repo import Journal
from niftybot.killswitch import KillSwitch
from niftybot.notifier.outbox import Outbox
from niftybot.notifier.router import CommandRouter
from niftybot.risk.engine import RiskEngine, week_start
from niftybot.runtime import Controller


@dataclass
class App:
    settings: Settings
    clock: Clock
    broker: Broker
    journal: Journal
    outbox: Outbox
    controller: Controller
    capital: CapitalManager
    risk: RiskEngine
    execution: ExecutionEngine
    killswitch: KillSwitch
    router: CommandRouter

    def tick(self) -> None:
        """Run once per tick and at least once per second."""
        self.execution.process()


def build_app(settings: Settings, clock: Clock, broker: Broker | None = None,
              instruments: dict[str, Instrument] | None = None,
              journal: Journal | None = None, **risk_kwargs) -> App:
    journal = journal or Journal("sqlite:///:memory:")
    outbox = Outbox()
    if broker is None:
        broker = PaperBroker(instruments or {}, settings.paper_capital, settings.costs, clock,
                             settings.orders_per_second,
                             supports_stop_orders=settings.execution.broker_supports_stop_orders)
    ctl = Controller(settings, clock)
    ctl.persist = lambda st: journal.set_state("bot_state", {
        "halted": st.halted, "halt_reason": st.halt_reason,
        "halt_until": st.halt_until.isoformat() if st.halt_until else None,
        "paused": st.paused})
    is_paper = lambda: ctl.state.mode == "paper"  # noqa: E731
    capital = CapitalManager(settings, broker, journal, clock, outbox.send, is_paper,
                             risk_override=lambda s: ctl.state.risk_overrides.get(s))
    risk = RiskEngine(settings, broker, journal, capital, ctl.state, clock, **risk_kwargs)
    holder: dict = {}
    execution = ExecutionEngine(settings, broker, journal, risk, clock, outbox.send, is_paper,
                                on_kill=lambda reason, scope: holder["ks"].trigger(reason, scope))
    ks = KillSwitch(ctl, execution.flatten_all, clock, settings.holidays, outbox.send)
    holder["ks"] = ks
    ctl.on_kill = lambda reason: ks.trigger(reason, None)
    ctl.on_login = broker.login
    ctl.week_pnl_provider = lambda: risk.day_pnl(
        None, risk._midnight(week_start(clock.now().date())))

    def positions_text() -> str:
        ps = broker.positions()
        wo = broker.working_orders()
        if not ps and not wo:
            return "No open positions or working orders."
        lines = [f"{p.symbol} {p.qty:+d} @ {p.avg_price:,.2f} ({p.product})" for p in ps]
        lines += [f"order {o.id} {o.side} {o.qty} {o.symbol} {o.order_type} @ {o.price}"
                  for o in wo]
        return "\n".join(lines)

    ctl.positions_provider = positions_text
    ctl.status_provider = lambda: (f"Capital: ₹{capital.tradable_capital():,.0f} tradable\n"
                                   f"Open trades: {len(execution.active())}")
    router = CommandRouter(settings.secrets.telegram_owner_chat_id, ctl,
                           settings.secrets.confirm_word.get_secret_value(),
                           settings.risk_confirm_above, settings.max_risk_per_trade)
    return App(settings, clock, broker, journal, outbox, ctl, capital, risk, execution, ks,
               router)
