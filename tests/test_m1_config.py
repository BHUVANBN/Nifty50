import json
import shutil
import subprocess
import sys

import pytest
import yaml

from niftybot.__main__ import main
from niftybot.config import DEFAULT_CONFIG_DIR, load_settings, masked_dump


def test_defaults_load(settings):
    assert settings.mode == "paper"
    assert settings.start_mode == "paper"
    assert all(not s.live for s in settings.sleeves.values())
    assert settings.min_rr == 1.5
    assert settings.orders_per_second == 2
    assert settings.secrets.telegram_owner_chat_id == 111


def test_secrets_masked(settings):
    dump = json.dumps(masked_dump(settings))
    assert "supersecretkey" not in dump
    assert "banana" not in dump
    assert "abcdefgh" not in dump
    assert "111" not in json.dumps(masked_dump(settings)["secrets"])


def test_always_starts_paper_even_if_config_says_live(tmp_path):
    d = tmp_path / "cfg"
    shutil.copytree(DEFAULT_CONFIG_DIR, d)
    raw = yaml.safe_load((d / "settings.yaml").read_text())
    raw["mode"] = "live"
    (d / "settings.yaml").write_text(yaml.safe_dump(raw))
    s = load_settings(d, tmp_path / "none.env")
    assert s.start_mode == "paper"


@pytest.mark.parametrize("path,value", [
    (("min_rr",), 0.5),
    (("orders_per_second",), 20),
    (("sleeves", "t4_futures", "risk_per_trade"), 0.05),
    (("tiers", "t3"), 50_000),
    (("unknown_key",), 1),
])
def test_invalid_config_rejected(tmp_path, path, value, capsys):
    d = tmp_path / "cfg"
    shutil.copytree(DEFAULT_CONFIG_DIR, d)
    raw = yaml.safe_load((d / "settings.yaml").read_text())
    node = raw
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value
    (d / "settings.yaml").write_text(yaml.safe_dump(raw))
    assert main(["--check", "--config-dir", str(d), "--env-file", str(tmp_path / "x")]) == 1
    assert "CONFIG INVALID" in capsys.readouterr().err


def test_check_cli_subprocess(tmp_path):
    env = tmp_path / ".env"
    env.write_text("ANGEL_API_SECRET=topsecret99\n")
    r = subprocess.run([sys.executable, "-m", "niftybot", "--check", "--env-file", str(env)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["start_mode"] == "paper"
    assert "topsecret99" not in r.stdout
    assert out["secrets"]["angel_api_secret"].startswith("****")
