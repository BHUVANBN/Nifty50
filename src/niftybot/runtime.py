"""Runtime state and the Telegram-facing controller.

The bot starts in PAPER mode every time. A sleeve trades real money only when
all three hold: its `live: true` flag is in settings.yaml (owner's commit), its
validation gates are recorded as passed, and the owner sent /go-live with the
confirmation word.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from niftybot.clock import Clock, in_market_hours, iso_week
from niftybot.config import Settings
from niftybot.logging_setup import get_logger

log = get_logger("runtime")


@dataclass
class BotState:
    mode: str = "paper"
    halted: bool = False
    halt_reason: str = ""
    halt_until: date | None = None       # earliest date /resume may clear a halt
    paused: bool = False
    live_sleeves: set[str] = field(default_factory=set)
    risk_overrides: dict[str, float] = field(default_factory=dict)
    last_risk_change_week: str | None = None
    logged_in_date: date | None = None

    def is_live(self, sleeve: str) -> bool:
        return self.mode == "live" and sleeve in self.live_sleeves

    @property
    def entries_allowed(self) -> bool:
        return not self.halted and not self.paused


class Controller:
    """Implements BotController for the router. Hooks are wired in main/app."""

    def __init__(self, settings: Settings, clock: Clock, state: BotState | None = None,
                 gates_passed: Callable[[str], bool] = lambda s: False):
        self.s = settings
        self.clock = clock
        self.state = state or BotState()
        self.state.mode = settings.start_mode  # always paper on start
        self.gates_passed = gates_passed
        self.expecting_totp = False
        # hooks
        self.on_login: Callable[[str], bool] = lambda code: False
        self.on_kill: Callable[[str], str] = lambda reason: "killed"
        self.status_provider: Callable[[], str] = lambda: ""
        self.positions_provider: Callable[[], str] = lambda: "No open positions."
        self.report_provider: Callable[[str], str] = lambda p: "No data yet."
        self.week_pnl_provider: Callable[[], float] = lambda: 0.0
        self.persist: Callable[[BotState], None] = lambda st: None

    # -- commands -----------------------------------------------------------
    def status_text(self) -> str:
        st = self.state
        state = "HALTED" if st.halted else ("PAUSED" if st.paused else "RUNNING")
        lines = [f"Mode: {st.mode.upper()}", f"State: {state}"]
        if st.halted:
            lines.append(f"Halt reason: {st.halt_reason}")
        lines.append("Live sleeves: " + (", ".join(sorted(st.live_sleeves)) or "none"))
        extra = self.status_provider()
        if extra:
            lines.append(extra)
        return "\n".join(lines)

    def positions_text(self) -> str:
        return self.positions_provider()

    def pause(self) -> str:
        self.state.paused = True
        self.persist(self.state)
        return "Paused: no new entries. Open trades keep their stops."

    def resume(self) -> str:
        st = self.state
        if st.halted:
            today = self.clock.now().date()
            if st.halt_until and today < st.halt_until:
                return f"Cannot resume before {st.halt_until.isoformat()} ({st.halt_reason})."
            st.halted = False
            st.halt_reason = ""
            st.halt_until = None
        st.paused = False
        self.persist(st)
        return "Resumed: entries allowed."

    def kill(self, reason: str) -> str:
        return self.on_kill(reason)

    def report(self, period: str) -> str:
        return self.report_provider(period)

    def set_risk(self, fraction: float) -> str:
        now = self.clock.now()
        if in_market_hours(now, self.s.holidays):
            return "Refused: /risk changes only outside market hours."
        week = iso_week(now.date())
        if self.state.last_risk_change_week == week:
            return "Refused: /risk can change at most once a week."
        if fraction > self.s.max_risk_per_trade:
            return f"Refused: capped at {self.s.max_risk_per_trade * 100:.1f}%."
        changed = []
        for name, sl in self.s.sleeves.items():
            cap = sl.risk_per_trade if sl.kind == "intraday" else self.s.max_risk_per_trade
            cur = self.state.risk_overrides.get(name, sl.risk_per_trade)
            new = min(fraction, cap)
            if new > cur and self.week_pnl_provider() < 0:
                return "Refused: risk never rises after losses (week P&L negative)."
            self.state.risk_overrides[name] = new
            changed.append(f"{name} {new * 100:.2f}%")
        self.state.last_risk_change_week = week
        self.persist(self.state)
        log.info("risk_changed", fraction=fraction)
        return "Risk per trade set: " + ", ".join(changed)

    def go_live(self, sleeve: str) -> str:
        sl = self.s.sleeves.get(sleeve)
        if sl is None:
            return f"Unknown sleeve {sleeve}."
        if not sl.live:
            return f"Refused: {sleeve} has live: false in settings.yaml (owner's commit flips it)."
        if not self.gates_passed(sleeve):
            return f"Refused: {sleeve} has not passed all validation gates."
        self.state.mode = "live"
        self.state.live_sleeves.add(sleeve)
        self.persist(self.state)
        log.warning("sleeve_live", sleeve=sleeve)
        return f"{sleeve} is now LIVE."

    def to_paper(self) -> str:
        self.state.mode = "paper"
        self.state.live_sleeves.clear()
        self.persist(self.state)
        return "All sleeves switched to PAPER."

    def submit_totp(self, code: str) -> str:
        self.expecting_totp = False
        ok = self.on_login(code)
        if ok:
            self.state.logged_in_date = self.clock.now().date()
            return "Logged in."
        self.expecting_totp = True
        return "Login failed — send a fresh code."

    # -- halts ----------------------------------------------------------------
    def halt(self, reason: str, until: date | None) -> None:
        st = self.state
        st.halted = True
        st.halt_reason = reason
        if until and (st.halt_until is None or until > st.halt_until):
            st.halt_until = until
        self.persist(st)
