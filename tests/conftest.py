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
