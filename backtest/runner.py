"""Event-driven backtests on the live code path: Strategy → RiskEngine →
ExecutionEngine → BacktestBroker (a PaperBroker fed by bars).

    uv run python -m backtest.runner swing    [--synthetic] [--start ...] [--end ...]
    uv run python -m backtest.runner intraday [--synthetic] [--start ...] [--end ...]
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import text

from niftybot.broker.backtest import BacktestBroker, bar_path
from niftybot.broker.base import Instrument, Tick
from niftybot.clock import IST, FakeClock
from niftybot.config import Settings, load_settings
from niftybot.execution.orders import ensure_delivery_stops, exit_position, move_stop
from niftybot.journal.repo import Journal
from niftybot.main import App, build_app
from niftybot.market_data.indicators import atr, session_vwap
from niftybot.risk.montecarlo import first_hit, signal_seed
from niftybot.strategy.base import MarketContext
from niftybot.strategy.intraday import IntradaySleeve
from niftybot.strategy.regime import RegimeModel, trend_label
from niftybot.strategy.swing_etf import SwingETF

ETF_INSTRUMENTS = {
    s: Instrument(s, "EQ", lot_size=1, tick_size=0.01, slippage=0.02)
    for s in ["NIFTYBEES", "BANKBEES", "GOLDBEES", "LIQUIDBEES"]
}
FUT_SYMBOL = "NIFTY-FUT"


def fut_instrument(lot_size: int = 65, margin_rate: float = 0.12,
                   slippage: float = 1.0) -> Instrument:
    return Instrument(FUT_SYMBOL, "FUT", lot_size=lot_size, tick_size=0.1, point_value=1.0,
                      margin_rate=margin_rate, slippage=slippage)


@dataclass
class BacktestResult:
    name: str
    equity: pd.Series
    trades: pd.DataFrame
    rejects: Counter
    halts: int
    signals: int
    notes: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)


def _bt_settings(settings: Settings, capital: float) -> Settings:
    ex = settings.execution.model_copy(update={"delivery_entry_timeout_sec": 7 * 86400})
    return settings.model_copy(update={"paper_capital": capital, "execution": ex})


def _make_app(settings: Settings, instruments: dict[str, Instrument], start: datetime,
              capital: float, **risk_kwargs) -> tuple[App, FakeClock]:
    s = _bt_settings(settings, capital)
    clock = FakeClock(start)
    broker = BacktestBroker(instruments, capital, s.costs, clock, s.orders_per_second,
                            supports_stop_orders=s.execution.broker_supports_stop_orders)
    app = build_app(s, clock, broker=broker, journal=Journal("sqlite:///:memory:"),
                    **risk_kwargs)
    return app, clock


def _auto_resume(app: App, today: date) -> bool:
    """Simulate the owner's /resume on the first day it is allowed."""
    st = app.controller.state
    if st.halted and (st.halt_until is None or st.halt_until <= today):
        st.halted = False
        st.halt_until = None
        st.halt_reason = ""
        app.execution.killed = False
        return True
    return False


REASON_RULES = ["R:R", "EV", "Monte Carlo", "halted", "paused", "outside the entry window",
                "loss limit hit", "max trades per day", "an intraday position is already open",
                "max positions", "already holding", "1-week expected shortfall",
                "correlated exposure", "1 lot exceeds", "margin", "intraday capital cap",
                "swing capital fully used", "stop/target on wrong side", "naked option",
                "no short selling", "unknown"]


def reason_group(reason: str) -> str:
    """Collapse a rejection reason to the rule that fired (drop the numbers)."""
    for rule in REASON_RULES:
        if reason.startswith(rule):
            return rule
    return reason


def _collect(app: App, name: str, equity: dict, halts: int, notes: list[str]) -> BacktestResult:
    trades = pd.DataFrame(app.journal.closed_trades())
    if not trades.empty:
        trades = trades.sort_values("closed_at").reset_index(drop=True)
    sig = app.journal._rows(text("select taken, reject_reason from signals"))
    rejects = Counter(reason_group(r["reject_reason"] or "") for r in sig if not r["taken"])
    eq = pd.Series(equity, dtype=float).sort_index()
    eq.index = pd.DatetimeIndex(eq.index)
    return BacktestResult(name, eq, trades, rejects, halts, len(sig), notes)


# -- swing (daily bars) ------------------------------------------------------------
def run_swing(settings: Settings, data: dict[str, pd.DataFrame], start: date, end: date,
              strategy: SwingETF | None = None, capital: float | None = None,
              instruments: dict[str, Instrument] | None = None,
              name: str = "t1_etf_swing", steps: int = 6) -> BacktestResult:
    capital = capital or settings.backtest.initial_capital
    strategy = strategy or SwingETF(settings.swing)
    instruments = instruments or {k: v for k, v in ETF_INSTRUMENTS.items() if k in data}
    app, clock = _make_app(settings, instruments, datetime.combine(start, time(9), IST),
                           capital)
    dates = sorted({ts.date() for df in data.values() for ts in df.index
                    if start <= ts.date() <= end})
    by_date = {s: {ts.date(): row for ts, row in df.iterrows()} for s, df in data.items()}
    equity: dict = {}
    halts = 0
    notes: list[str] = []
    liquid_days = 0
    for d in dates:
        clock.set(datetime.combine(d, time(9, 0), IST))
        if _auto_resume(app, d):
            halts += 1
        app.risk.start_of_day()
        ensure_delivery_stops(app.execution)
        bars = {s: by_date[s][d] for s in data if d in by_date[s] and s in instruments}
        paths = {s: bar_path(b["open"], b["high"], b["low"], b["close"], steps)
                 for s, b in bars.items()}
        t0 = datetime.combine(d, time(9, 15, 1), IST)
        span = datetime.combine(d, time(15, 19, 59), IST) - t0
        n = 3 * steps + 1
        for k in range(n):
            clock.set(t0 + span * (k / (n - 1)))
            for s, p in paths.items():
                app.broker.on_tick(Tick(s, clock.now(), float(p[k])))
                app.tick()
        # 15:20 daily run: manage holdings, then new entries
        clock.set(datetime.combine(d, time(15, 20), IST))
        ctx = MarketContext(clock.now(), {s: df.loc[:pd.Timestamp(d, tz=IST) + pd.Timedelta(
            hours=23)].iloc[-400:] for s, df in data.items()})
        held = {}
        for mt in app.execution.active():
            if mt.sig.product == "DELIVERY" and mt.open_qty > 0 and not mt.closing:
                held[mt.sig.instrument] = mt.stop_trigger
        for act in strategy.manage(ctx, held):
            if act.kind == "exit":
                exit_position(app.execution, act.symbol, act.reason)
            elif act.kind == "move_stop":
                move_stop(app.execution, act.symbol, act.price)
        ctx.extra["held"] = set(held) | {mt.sig.instrument for mt in app.execution.active()}
        for sig in strategy.on_bar(ctx):
            app.execution.handle_signal(sig)
        # end of session: unfilled entries from an earlier session are cancelled
        clock.set(datetime.combine(d, time(15, 30), IST))
        for mt in app.execution.active():
            o = app.broker.get_order(mt.entry_oid) if mt.entry_oid else None
            if o is not None and o.working and mt.placed_at.date() < d:
                app.broker.cancel(o.id)
        app.tick()
        if settings.backtest.park_idle_in_liquid and not strategy.regime_on(ctx):
            idle = max(0.0, app.broker.funds().available)
            app.broker.ledger.cash += idle * settings.backtest.liquid_yield / 252
            liquid_days += 1
        equity[pd.Timestamp(d)] = app.capital.equity()
    notes.append(f"idle cash parked in the liquid ETF on {liquid_days} regime-off days")
    return _collect(app, name, equity, halts, notes)


# -- intraday (5-minute bars) ---------------------------------------------------------
def daily_from_5m(df5: pd.DataFrame) -> pd.DataFrame:
    g = df5.groupby(df5.index.date)
    d = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(),
                      "low": g["low"].min(), "close": g["close"].last(),
                      "volume": g["volume"].sum()})
    d.index = pd.DatetimeIndex(d.index)
    return d


def build_features(df5: pd.DataFrame, settings: Settings,
                   vix: pd.Series | None = None) -> pd.DataFrame:
    """One row per session: regime features known at 09:45 and the trend label."""
    daily = daily_from_5m(df5)
    datr = atr(daily, 14).shift(1)                       # known before the open
    prev_close = daily["close"].shift(1)
    or_end = settings.trend_orb.opening_range_end
    rows = {}
    vixd = None
    if vix is not None:
        vixd = vix.copy()
        vixd.index = pd.DatetimeIndex([x.date() for x in vix.index])
    for d, day in df5.groupby(df5.index.date):
        dts = pd.Timestamp(d)
        a = datr.get(dts)
        pc = prev_close.get(dts)
        ends = [ts + timedelta(minutes=5) for ts in day.index]
        orb = day[[e.time() <= or_end for e in ends]]
        if a is None or pc is None or not np.isfinite(a) or orb.empty:
            continue
        orh, orl = float(orb["high"].max()), float(orb["low"].min())
        f = {"gap_atr": (day["open"].iloc[0] - pc) / a, "orw_atr": (orh - orl) / a,
             "or_high": orh, "or_low": orl, "datr": a,
             "label": trend_label(float(day["close"].iloc[-1]), orh, orl, a)}
        if vixd is not None:
            prior = vixd[vixd.index < dts]
            if len(prior) >= 2:
                f["vix"] = float(prior.iloc[-1])
                f["vix_chg"] = float(prior.iloc[-1] / prior.iloc[-2] - 1)
                f["vix_mean20"] = float(prior.iloc[-20:].mean())
        rows[dts] = f
    return pd.DataFrame.from_dict(rows, orient="index")


def run_intraday(settings: Settings, df5: pd.DataFrame, start: date, end: date,
                 model: RegimeModel | Callable[[date], RegimeModel | None] | None,
                 vix: pd.Series | None = None, capital: float | None = None,
                 instrument: Instrument | None = None, name: str = "t4_futures",
                 use_mc: bool = True, steps: int = 3) -> BacktestResult:
    capital = capital or settings.backtest.initial_capital
    inst = instrument or fut_instrument()
    feats = build_features(df5, settings, vix)
    model_for = model if callable(model) and not isinstance(model, RegimeModel) \
        else (lambda d: model)
    df5 = df5.copy()
    df5["vwap"] = session_vwap(df5)
    df5["atr5"] = atr(df5, 14)
    df5["ret"] = df5["close"].pct_change()
    sessions = {d: g for d, g in df5.groupby(df5.index.date)}
    days = sorted(sessions)
    ret_rows = {d: g["ret"].values for d, g in sessions.items() if len(g) == 75}
    state = {"day": None, "bar": 0}

    def mc_provider(sig):
        d = state["day"]
        hist = [ret_rows[x] for x in days if x < d and x in ret_rows][-settings.montecarlo
                                                                         .lookback_sessions:]
        if len(hist) < 20:
            return None
        mat = np.vstack(hist)
        mat[:, 0] = 0.0                                  # overnight gap not part of the path
        end_bar = 71                                     # bar starting 15:10
        return first_hit(mat, state["bar"], end_bar, sig.entry, sig.stop, sig.target,
                         sig.side, paths=settings.montecarlo.paths,
                         seed=signal_seed(sig.strategy, d, state["bar"], sig.side))

    app, clock = _make_app(settings, {inst.symbol: inst},
                           datetime.combine(start, time(9), IST), capital,
                           mc=mc_provider if use_mc else (lambda s: None))
    sleeve = IntradaySleeve(settings, name)
    equity: dict = {}
    halts = 0
    modes: Counter = Counter()
    sigma_hist: list[float] = []
    for d in days:
        g = sessions[d]
        sd = np.nanstd(g["ret"].values[1:])
        if not (start <= d <= end):
            sigma_hist.append(sd)
            continue
        clock.set(datetime.combine(d, time(9, 0), IST))
        if _auto_resume(app, d):
            halts += 1
        app.risk.start_of_day()
        sigma5 = float(np.mean(sigma_hist[-20:])) if sigma_hist else float(sd)
        f = feats.loc[pd.Timestamp(d)].to_dict() if pd.Timestamp(d) in feats.index else None
        m = model_for(d)
        p = m.p_trend(f) if (m is not None and f is not None) else 0.5
        mode = sleeve.mode(p)
        modes[mode] += 1
        state["day"] = d
        for i, (ts, b) in enumerate(g.iterrows()):
            app.broker.replay_bar(inst.symbol, ts.to_pydatetime(), timedelta(minutes=5),
                                  b["open"], b["high"], b["low"], b["close"], b["volume"],
                                  after_tick=app.tick, steps=steps)
            close_t = ts.to_pydatetime() + timedelta(minutes=5)
            clock.set(close_t)
            app.tick()
            if f is None or close_t.time() <= settings.trend_orb.opening_range_end:
                continue
            state["bar"] = i + 1
            sofar = g.iloc[: i + 1]
            ctx = MarketContext(clock.now(), {inst.symbol: sofar}, {
                "fut_symbol": inst.symbol, "or": (f["or_high"], f["or_low"]),
                "close": float(b["close"]), "vwap": float(b["vwap"]),
                "sigma5": sigma5, "atr5": float(b["atr5"]) if np.isfinite(b["atr5"]) else 0.0,
                "breadth": None, "mode": mode, "p_trend": p,
                "dev_series": sofar["close"] - sofar["vwap"],
                "vix": f.get("vix"), "vix_mean20": f.get("vix_mean20")})
            sig = sleeve.on_bar(ctx)
            if sig is not None:
                app.execution.handle_signal(sig)
        sigma_hist.append(sd)
        clock.set(datetime.combine(d, time(15, 30), IST))
        app.tick()
        if not app.broker.is_flat():
            raise RuntimeError(f"{d}: intraday position not flat at the close")
        equity[pd.Timestamp(d)] = app.capital.equity()
    res = _collect(app, name, equity, halts,
                   [f"regime modes: {dict(modes)}",
                    f"filter blocks: {dict(sleeve.blocked_reasons)}"])
    res.extra["modes"] = dict(modes)
    return res


def main(argv=None) -> int:
    from backtest.reports import write_report
    from backtest.synthetic import daily_etfs, intraday_future
    from backtest.walkforward import run_intraday_walkforward

    p = argparse.ArgumentParser(prog="backtest.runner")
    p.add_argument("kind", choices=["swing", "intraday"])
    p.add_argument("--synthetic", action="store_true")
    p.add_argument("--start", type=date.fromisoformat)
    p.add_argument("--end", type=date.fromisoformat)
    p.add_argument("--out", default="backtest/output")
    p.add_argument("--capital", type=float, default=None,
                   help="initial capital (default: backtest.initial_capital)")
    p.add_argument("--no-mc", action="store_true",
                   help="diagnostic only: disable the pre-trade Monte Carlo check")
    a = p.parse_args(argv)
    import logging

    from niftybot.logging_setup import configure
    configure(level=logging.WARNING)
    settings = load_settings(env_file=None)
    if a.capital:
        settings = settings.model_copy(update={"backtest": settings.backtest.model_copy(
            update={"initial_capital": a.capital})})
    if a.kind == "swing":
        start, end = a.start or date(2015, 1, 1), a.end or date(2026, 11, 30)
        if a.synthetic:
            data = daily_etfs(start - timedelta(days=450), end)
        else:
            from backtest.data import load
            data = {s: load(s, "1d") for s in settings.swing.universe_etfs}
        res = run_swing(settings, data, start, end)
        bench = data["NIFTYBEES"]["close"]
        write_report(res, settings, a.out, synthetic=a.synthetic, benchmark=bench)
    else:
        start, end = a.start or date(2023, 1, 1), a.end or date(2026, 11, 30)
        if a.synthetic:
            df5, vix = intraday_future(start, end)
        else:
            from backtest.data import load
            df5 = load(FUT_SYMBOL, "5m")
            vix = load("INDIAVIX", "1d")["close"]
        res = run_intraday_walkforward(settings, df5, vix, start, end, use_mc=not a.no_mc)
        write_report(res, settings, a.out, synthetic=a.synthetic, log=False if a.no_mc else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
