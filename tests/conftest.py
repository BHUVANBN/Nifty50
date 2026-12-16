from pathlib import Path

import pytest

from niftybot.config import DEFAULT_CONFIG_DIR, load_settings


@pytest.fixture
def settings(tmp_path: Path, monkeypatch):
    for k in ["TELEGRAM_OWNER_CHAT_ID", "TELEGRAM_BOT_TOKEN", "CONFIRM_WORD", "MODE"]:
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_OWNER_CHAT_ID=111\nTELEGRAM_BOT_TOKEN=123:abcdefgh\n"
                   "CONFIRM_WORD=banana\nANGEL_API_KEY=supersecretkey\nMODE=paper\n")
    return load_settings(DEFAULT_CONFIG_DIR, env)


from datetime import datetime  # noqa: E402

from niftybot.broker.base import Instrument, Tick  # noqa: E402
from niftybot.broker.paper import PaperBroker  # noqa: E402
from niftybot.clock import IST, FakeClock  # noqa: E402
from niftybot.journal.repo import Journal  # noqa: E402

FUT = Instrument("NIFTY-FUT", "FUT", lot_size=65, tick_size=0.1, point_value=1.0,
                 margin_rate=0.12, slippage=1.0)
ETF = Instrument("NIFTYBEES", "EQ", lot_size=1, tick_size=0.01, slippage=0.02)
OPT = Instrument("NIFTY-CE", "OPT", lot_size=65, tick_size=0.05, slippage=0.5)


@pytest.fixture
def clock():
    return FakeClock(datetime(2026, 12, 16, 9, 50, tzinfo=IST))


@pytest.fixture
def journal():
    return Journal("sqlite:///:memory:")


@pytest.fixture
def paper(settings, clock):
    return PaperBroker({i.symbol: i for i in (FUT, ETF, OPT)}, settings.paper_capital,
                       settings.costs, clock, settings.orders_per_second)


def tick(broker, clock, symbol, px, dt=1.0):
    clock.advance(dt)
    broker.on_tick(Tick(symbol, clock.now(), px))
