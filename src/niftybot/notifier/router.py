"""Owner-only Telegram command router with TOTP intake.

Pure logic: takes an incoming message, talks to a `BotController`, returns the
reply text and whether to delete the message. The transport is separate.
"""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from typing import Protocol

from niftybot.logging_setup import get_logger

log = get_logger("notifier.router")
TOTP_RE = re.compile(r"^\s*\d{6}\s*$")


@dataclass
class Incoming:
    chat_id: int
    message_id: int
    text: str


@dataclass
class Reply:
    text: str | None
    delete_incoming: bool = False


class BotController(Protocol):
    expecting_totp: bool

    def status_text(self) -> str: ...
    def positions_text(self) -> str: ...
    def pause(self) -> str: ...
    def resume(self) -> str: ...
    def kill(self, reason: str) -> str: ...
    def report(self, period: str) -> str: ...
    def set_risk(self, fraction: float) -> str: ...
    def go_live(self, sleeve: str) -> str: ...
    def to_paper(self) -> str: ...
    def submit_totp(self, code: str) -> str: ...


class CommandRouter:
    def __init__(self, owner_chat_id: int | None, controller: BotController,
                 confirm_word: str, risk_confirm_above: float, max_risk: float):
        self.owner = owner_chat_id
        self.ctl = controller
        self._confirm = confirm_word
        self._risk_confirm_above = risk_confirm_above
        self._max_risk = max_risk
        self._pending: tuple[str, object] | None = None  # (action, arg) awaiting confirm

    def _confirmed(self, word: str) -> bool:
        return bool(self._confirm) and hmac.compare_digest(word.strip(), self._confirm)

    def handle(self, msg: Incoming) -> Reply:
        if self.owner is None or msg.chat_id != self.owner:
            log.warning("ignored_message_from_unknown_chat", chat_id=msg.chat_id)
            return Reply(None)

        text = msg.text.strip()

        if TOTP_RE.match(text):
            if not self.ctl.expecting_totp:
                return Reply("No TOTP expected right now; message deleted.", delete_incoming=True)
            # Never log the code. Log in immediately and delete the message.
            result = self.ctl.submit_totp(text)
            return Reply(result, delete_incoming=True)

        if self._pending is not None and not text.startswith("/"):
            action, arg = self._pending
            self._pending = None
            if not self._confirmed(text):
                return Reply("Confirmation word wrong — cancelled.", delete_incoming=True)
            if action == "go_live":
                return Reply(self.ctl.go_live(str(arg)), delete_incoming=True)
            if action == "risk":
                return Reply(self.ctl.set_risk(float(arg)), delete_incoming=True)

        parts = text.split()
        cmd = parts[0].lower().split("@")[0] if parts else ""
        args = parts[1:]
        self._pending = None

        match cmd:
            case "/status":
                return Reply(self.ctl.status_text())
            case "/positions":
                return Reply(self.ctl.positions_text())
            case "/pause":
                return Reply(self.ctl.pause())
            case "/resume":
                return Reply(self.ctl.resume())
            case "/kill":
                return Reply(self.ctl.kill("owner /kill"))
            case "/report":
                period = args[0].lower() if args else "day"
                if period not in ("day", "week"):
                    return Reply("Usage: /report day | /report week")
                return Reply(self.ctl.report(period))
            case "/risk":
                return self._risk(args)
            case "/go-live" | "/go_live":
                if not args:
                    return Reply("Usage: /go-live <sleeve>")
                self._pending = ("go_live", args[0])
                return Reply(f"Send the confirmation word to switch {args[0]} to LIVE.")
            case "/paper":
                return Reply(self.ctl.to_paper())
            case _:
                return Reply("Commands: /status /positions /pause /resume /kill "
                             "/report day|week /risk <pct> /go-live <sleeve> /paper")

    def _risk(self, args: list[str]) -> Reply:
        try:
            pct = float(args[0].rstrip("%"))
        except (IndexError, ValueError):
            return Reply("Usage: /risk 0.5  (percent per trade, max 1.0)")
        frac = pct / 100
        if frac <= 0:
            return Reply("Risk must be positive.")
        if frac > self._max_risk:
            return Reply(f"Refused: risk capped at {self._max_risk * 100:.1f}%.")
        if frac > self._risk_confirm_above:
            self._pending = ("risk", frac)
            return Reply(f"Risk {pct}% is above {self._risk_confirm_above * 100:.1f}%. "
                         "Send the confirmation word.")
        return Reply(self.ctl.set_risk(frac))
