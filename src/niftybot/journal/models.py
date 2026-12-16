"""SQLite schema (spec: Data sources and storage). The journal is the single
source of truth for P&L and for the Capital Manager."""

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
)

metadata = MetaData()

signals = Table(
    "signals", metadata,
    Column("id", Integer, primary_key=True),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("strategy", String, nullable=False),
    Column("sleeve", String, nullable=False, server_default=""),
    Column("instrument", String, nullable=False),
    Column("side", String, nullable=False),
    Column("entry", Float), Column("stop", Float), Column("target", Float),
    Column("p_win", Float), Column("rr", Float), Column("ev", Float),
    Column("taken", Boolean, nullable=False),
    Column("reject_reason", String),
    Column("paper", Boolean, nullable=False, server_default="1"),
)

orders = Table(
    "orders", metadata,
    Column("id", Integer, primary_key=True),
    Column("signal_id", Integer, ForeignKey("signals.id")),
    Column("trade_id", Integer),
    Column("broker_order_id", String, index=True),
    Column("kind", String, nullable=False),     # entry/stop/target/exit
    Column("symbol", String, nullable=False, server_default=""),
    Column("side", String, nullable=False),
    Column("qty", Integer, nullable=False),
    Column("limit_price", Float),
    Column("trigger_price", Float),
    Column("status", String, nullable=False),
    Column("ts_placed", DateTime(timezone=True)),
    Column("ts_updated", DateTime(timezone=True)),
)

fills = Table(
    "fills", metadata,
    Column("id", Integer, primary_key=True),
    Column("order_id", Integer, ForeignKey("orders.id")),
    Column("qty", Integer, nullable=False),
    Column("price", Float, nullable=False),
    Column("charges", Float, nullable=False, server_default="0"),
    Column("cash_delta", Float, nullable=False, server_default="0"),
    Column("ts", DateTime(timezone=True), nullable=False),
)

trades = Table(
    "trades", metadata,
    Column("id", Integer, primary_key=True),
    Column("signal_id", Integer, ForeignKey("signals.id")),
    Column("strategy", String, nullable=False, server_default=""),
    Column("sleeve", String, nullable=False, server_default=""),
    Column("symbol", String, nullable=False, server_default=""),
    Column("side", String, nullable=False, server_default="BUY"),
    Column("product", String, nullable=False, server_default="INTRADAY"),
    Column("qty", Integer, nullable=False),
    Column("entry_price", Float),
    Column("stop_price", Float),
    Column("exit_price", Float),
    Column("exit_reason", String),
    Column("gross_pnl", Float),
    Column("charges", Float),
    Column("net_pnl", Float),
    Column("r_multiple", Float),
    Column("risk_rs", Float),
    Column("opened_at", DateTime(timezone=True)),
    Column("closed_at", DateTime(timezone=True)),
    Column("paper", Boolean, nullable=False, server_default="1"),
)

cash_events = Table(
    "cash_events", metadata,
    Column("id", Integer, primary_key=True),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("kind", String, nullable=False),      # deposit/withdrawal/charge/baseline
    Column("amount", Float, nullable=False),
    Column("balance_after", Float, nullable=False),
)

daily_summary = Table(
    "daily_summary", metadata,
    Column("date", Date, primary_key=True),
    Column("trades", Integer), Column("net_pnl", Float), Column("win_rate", Float),
    Column("capital_eod", Float), Column("peak_capital", Float), Column("drawdown", Float),
)

state = Table(
    "state", metadata,
    Column("key", String, primary_key=True),
    Column("value", String),
)
