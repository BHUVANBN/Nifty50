"""Journal repository: thin, explicit SQL over SQLAlchemy Core."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, func, insert, select, update
from sqlalchemy.engine import Engine

from niftybot.clock import IST
from niftybot.journal import models as m


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=IST)


class Journal:
    def __init__(self, url: str = "sqlite:///:memory:"):
        if url.startswith("sqlite:///") and ":memory:" not in url:
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        self.engine: Engine = create_engine(url, future=True)
        m.metadata.create_all(self.engine)
        self.trade_version = 0          # bumped on every trades-table write (cache key)
        self._cache: dict = {}

    def _ins(self, table, **vals) -> int:
        with self.engine.begin() as c:
            return c.execute(insert(table).values(**vals)).inserted_primary_key[0]

    def _upd(self, table, id_: int, **vals) -> None:
        with self.engine.begin() as c:
            c.execute(update(table).where(table.c.id == id_).values(**vals))

    def _rows(self, stmt) -> list[dict]:
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(stmt)]

    # -- signals / orders / fills -------------------------------------------
    def record_signal(self, ts, sig, rr: float | None, ev: float | None, taken: bool,
                      reject_reason: str | None, paper: bool) -> int:
        return self._ins(m.signals, ts=ts, strategy=sig.strategy, sleeve=sig.sleeve,
                         instrument=sig.instrument, side=sig.side, entry=sig.entry,
                         stop=sig.stop, target=sig.target, p_win=sig.p_win, rr=rr, ev=ev,
                         taken=taken, reject_reason=reject_reason, paper=paper)

    def record_order(self, *, signal_id, trade_id, broker_order_id, kind, symbol, side, qty,
                     limit_price, trigger_price, status, ts) -> int:
        return self._ins(m.orders, signal_id=signal_id, trade_id=trade_id,
                         broker_order_id=broker_order_id, kind=kind, symbol=symbol,
                         side=side, qty=qty, limit_price=limit_price,
                         trigger_price=trigger_price, status=status, ts_placed=ts,
                         ts_updated=ts)

    def update_order(self, order_row_id: int, ts, **vals) -> None:
        self._upd(m.orders, order_row_id, ts_updated=ts, **vals)

    def record_fill(self, order_row_id: int, qty: int, price: float, charges: float,
                    cash_delta: float, ts) -> int:
        return self._ins(m.fills, order_id=order_row_id, qty=qty, price=price,
                         charges=charges, cash_delta=cash_delta, ts=ts)

    def orders_for_trade(self, trade_id: int) -> list[dict]:
        return self._rows(select(m.orders).where(m.orders.c.trade_id == trade_id))

    # -- trades ---------------------------------------------------------------
    def _bump(self) -> None:
        self.trade_version += 1
        self._cache.clear()

    def open_trade(self, *, signal_id, strategy, sleeve, symbol, side, product, qty,
                   entry_price, stop_price, risk_rs, opened_at, paper) -> int:
        self._bump()
        return self._ins(m.trades, signal_id=signal_id, strategy=strategy, sleeve=sleeve,
                         symbol=symbol, side=side, product=product, qty=qty,
                         entry_price=entry_price, stop_price=stop_price, risk_rs=risk_rs,
                         opened_at=opened_at, paper=paper)

    def update_trade(self, trade_id: int, **vals) -> None:
        self._bump()
        self._upd(m.trades, trade_id, **vals)

    def close_trade(self, trade_id: int, *, exit_price, exit_reason, gross_pnl, charges,
                    closed_at) -> None:
        t = self.trade(trade_id)
        net = gross_pnl - charges
        r = net / t["risk_rs"] if t["risk_rs"] else None
        self._bump()
        self._upd(m.trades, trade_id, exit_price=exit_price, exit_reason=exit_reason,
                  gross_pnl=gross_pnl, charges=charges, net_pnl=net, r_multiple=r,
                  closed_at=closed_at)

    def trade(self, trade_id: int) -> dict:
        return self._rows(select(m.trades).where(m.trades.c.id == trade_id))[0]

    def open_trades(self) -> list[dict]:
        key = ("open",)
        if key not in self._cache:
            self._cache[key] = self._rows(select(m.trades).where(m.trades.c.closed_at.is_(None)))
        return [dict(r) for r in self._cache[key]]

    def closed_trades(self, since: datetime | None = None, sleeve: str | None = None,
                      strategy: str | None = None, limit: int | None = None) -> list[dict]:
        q = select(m.trades).where(m.trades.c.closed_at.is_not(None))
        if since is not None:
            q = q.where(m.trades.c.closed_at >= since)
        if sleeve:
            q = q.where(m.trades.c.sleeve == sleeve)
        if strategy:
            q = q.where(m.trades.c.strategy == strategy)
        q = q.order_by(m.trades.c.closed_at.desc())
        if limit:
            q = q.limit(limit)
        rows = self._rows(q)
        for r in rows:
            r["closed_at"] = _aware(r["closed_at"])
            r["opened_at"] = _aware(r["opened_at"])
        return rows

    def trades_opened_since(self, since: datetime, sleeve: str | None = None) -> int:
        q = select(func.count()).select_from(m.trades).where(m.trades.c.opened_at >= since)
        if sleeve:
            q = q.where(m.trades.c.sleeve == sleeve)
        with self.engine.connect() as c:
            return int(c.execute(q).scalar_one())

    def realised_net_since(self, since: datetime, sleeve: str | None = None) -> float:
        key = ("realised", since, sleeve)
        if key not in self._cache:
            self._cache[key] = sum(t["net_pnl"] or 0 for t in self.closed_trades(since, sleeve))
        return self._cache[key]

    # -- cash ledger (fills) ----------------------------------------------------
    def cash_flow_since(self, since: datetime | None) -> tuple[float, float]:
        """(sum of cash_delta, sum of charges) over fills after `since`."""
        q = select(func.coalesce(func.sum(m.fills.c.cash_delta), 0.0),
                   func.coalesce(func.sum(m.fills.c.charges), 0.0))
        if since is not None:
            q = q.where(m.fills.c.ts > since)
        with self.engine.connect() as c:
            a, b = c.execute(q).one()
        return float(a), float(b)

    def record_cash_event(self, ts, kind: str, amount: float, balance_after: float) -> int:
        return self._ins(m.cash_events, ts=ts, kind=kind, amount=amount,
                         balance_after=balance_after)

    def cash_events(self) -> list[dict]:
        return self._rows(select(m.cash_events).order_by(m.cash_events.c.id))

    # -- daily summary / state ---------------------------------------------------
    def upsert_daily(self, d: date, **vals) -> None:
        with self.engine.begin() as c:
            exists = c.execute(select(m.daily_summary.c.date)
                               .where(m.daily_summary.c.date == d)).first()
            if exists:
                c.execute(update(m.daily_summary).where(m.daily_summary.c.date == d)
                          .values(**vals))
            else:
                c.execute(insert(m.daily_summary).values(date=d, **vals))

    def daily(self) -> list[dict]:
        return self._rows(select(m.daily_summary).order_by(m.daily_summary.c.date))

    def get_state(self, key: str, default: Any = None) -> Any:
        rows = self._rows(select(m.state.c.value).where(m.state.c.key == key))
        return json.loads(rows[0]["value"]) if rows else default

    def set_state(self, key: str, value: Any) -> None:
        v = json.dumps(value, default=str)
        with self.engine.begin() as c:
            if c.execute(select(m.state.c.key).where(m.state.c.key == key)).first():
                c.execute(update(m.state).where(m.state.c.key == key).values(value=v))
            else:
                c.execute(insert(m.state).values(key=key, value=v))
