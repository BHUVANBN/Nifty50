"""Telegram message templates. Paper-mode messages start with [PAPER]."""

from __future__ import annotations

from dataclasses import dataclass


def _rs(x: float) -> str:
    sign = "-" if x < 0 else ""
    return f"{sign}₹{abs(x):,.0f}"


def _px(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def prefix(paper: bool) -> str:
    return "[PAPER] " if paper else ""


@dataclass
class TradeAlert:
    paper: bool
    instrument: str
    strategy: str
    strategy_note: str
    side: str
    qty: int
    filled: int
    entry: float
    stop: float
    target: float
    point_value: float
    rr: float
    risk_pct: float
    ev: float
    p_win: float
    costs: float
    order_id: str
    mc_target: float | None = None
    mc_stop: float | None = None
    mc_open: float | None = None


def trade_placed(a: TradeAlert) -> str:
    stop_pts = a.stop - a.entry if a.side == "BUY" else a.entry - a.stop
    tgt_pts = a.target - a.entry if a.side == "BUY" else a.entry - a.target
    lines = [
        f"{prefix(a.paper)}TRADE PLACED — {a.instrument}",
        f"Strategy: {a.strategy}" + (f" ({a.strategy_note})" if a.strategy_note else ""),
        f"{a.side} {a.qty} @ {_px(a.entry)} limit (filled {a.filled})",
        f"Stop: {_px(a.stop)} ({stop_pts:+.0f} pts = {_rs(stop_pts * a.qty * a.point_value)})",
        f"Target: {_px(a.target)} ({tgt_pts:+.0f} pts = +{_rs(tgt_pts * a.qty * a.point_value)})",
        f"R:R {a.rr:.1f} | Risk {a.risk_pct * 100:.1f}% of capital",
    ]
    if a.mc_target is not None:
        lines.append(f"Monte Carlo: target first {a.mc_target:.0%} | stop first "
                     f"{a.mc_stop:.0%} | open {a.mc_open:.0%}")
    lines.append(f"Expected value: {'+' if a.ev >= 0 else ''}{_rs(a.ev)} "
                 f"(p_win {a.p_win:.2f}, the lower estimate)")
    lines.append(f"Est. costs: {_rs(a.costs)} | Order ID {a.order_id}")
    return "\n".join(lines)


def signal_rejected(paper: bool, strategy: str, instrument: str, reason: str) -> str:
    return f"{prefix(paper)}SIGNAL REJECTED — {strategy} {instrument}\nReason: {reason}"


def exit_msg(paper: bool, instrument: str, pnl: float, r: float, reason: str) -> str:
    return (f"{prefix(paper)}EXIT — {instrument}\nResult: {'+' if pnl >= 0 else ''}{_rs(pnl)} "
            f"({r:+.2f}R)\nReason: {reason}")


def cash_event(paper: bool, kind: str, amount: float, tradable: float, risk_rs: float) -> str:
    return (f"{prefix(paper)}{kind.upper()} DETECTED: {_rs(abs(amount))}\n"
            f"New tradable capital: {_rs(tradable)}\nNew risk per trade: {_rs(risk_rs)}")


def alert(paper: bool, text: str) -> str:
    return f"{prefix(paper)}⚠️ ALERT: {text}"


def totp_request() -> str:
    return "Reply with today's Angel One TOTP"


def morning_brief(paper: bool, funds: float, tradable: float, risk_rs: float,
                  events: list[str], globals_: str) -> str:
    ev = ", ".join(events) if events else "none"
    return (f"{prefix(paper)}MORNING BRIEF\nFunds: {_rs(funds)}\nTradable capital: "
            f"{_rs(tradable)}\nRisk per trade: {_rs(risk_rs)}\nEvents today: {ev}\n"
            f"Overnight: {globals_}")


def regime(paper: bool, p_trend: float, mode: str, why: str) -> str:
    return f"{prefix(paper)}REGIME 09:45 — P(trend) {p_trend:.2f} → {mode}\n{why}"


def daily_summary(paper: bool, trades: int, gross: float, net: float, charges: float,
                  win_rate: float, capital: float, drawdown: float) -> str:
    return (f"{prefix(paper)}DAILY SUMMARY\nTrades: {trades}\nGross P&L: {_rs(gross)}\n"
            f"Net P&L: {_rs(net)}\nCharges: {_rs(charges)}\nWin rate: {win_rate:.0%}\n"
            f"Capital: {_rs(capital)}\nDrawdown from peak: {drawdown:.1%}")


def tier_change(paper: bool, old: int, new: int, sleeves: list[str]) -> str:
    return (f"{prefix(paper)}TIER CHANGE T{old} → T{new}\nSleeves now trading real money: "
            f"{', '.join(sleeves) or 'none (paper only)'}")
