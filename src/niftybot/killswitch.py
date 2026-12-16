"""Kill switch: /kill, a breached loss limit or a reconciliation mismatch all
cancel every open order, close every position with limit orders and set HALTED.
Only /resume clears it — not before the next trading day after a daily-limit
halt, nor before next week after a weekly-limit halt."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, timedelta

from niftybot.clock import Clock, is_trading_day
from niftybot.logging_setup import get_logger
from niftybot.notifier import templates as T
from niftybot.runtime import Controller

log = get_logger("killswitch")


def next_trading_day(d: date, holidays: Iterable[date]) -> date:
    n = d + timedelta(days=1)
    while not is_trading_day(n, holidays):
        n += timedelta(days=1)
    return n


def next_week_start(d: date, holidays: Iterable[date]) -> date:
    monday = d + timedelta(days=7 - d.weekday())
    return monday if is_trading_day(monday, holidays) else next_trading_day(monday, holidays)


class KillSwitch:
    def __init__(self, controller: Controller, flatten: Callable[[str], None], clock: Clock,
                 holidays: Iterable[date], send: Callable[[str], None]):
        self.ctl = controller
        self.flatten = flatten
        self.clock = clock
        self.holidays = list(holidays)
        self.send = send

    def trigger(self, reason: str, scope: str | None = None) -> str:
        today = self.clock.now().date()
        until = None
        if scope == "day":
            until = next_trading_day(today, self.holidays)
        elif scope == "week":
            until = next_week_start(today, self.holidays)
        log.warning("kill_switch", reason=reason, scope=scope)
        self.ctl.halt(reason, until)
        self.flatten("kill")
        msg = f"KILL SWITCH — {reason}. All orders cancelled, positions closing. State HALTED."
        if until:
            msg += f" /resume allowed from {until.isoformat()}."
        self.send(T.alert(self.ctl.state.mode == "paper", msg))
        return msg
