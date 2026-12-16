"""Settings loaded from config/settings.yaml and .env (pydantic-validated).

Every tunable number lives in YAML. Secrets come only from the environment / .env
and are held as SecretStr so they never print.
"""

from __future__ import annotations

import os
import re
from datetime import date, time
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_DIR = ROOT / "config"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=False)


class Tiers(_Strict):
    t2: float
    t3: float
    t4: float
    promote_buffer: float = Field(ge=0)
    promote_days: int = Field(ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> Tiers:
        if not (0 < self.t2 < self.t3 < self.t4):
            raise ValueError("tier thresholds must satisfy 0 < t2 < t3 < t4")
        return self


class Sleeve(_Strict):
    live: bool = False
    risk_per_trade: float = Field(gt=0, le=0.01)
    kind: Literal["swing", "intraday"]
    tier: int = Field(ge=1, le=4)
    max_positions: int | None = None
    max_trades_per_day: int | None = None


class Schedule(_Strict):
    start: time
    totp_deadline: time
    entries_from: time
    entries_until: time
    square_off: time
    swing_run: time
    summary: time

    @model_validator(mode="after")
    def _ordered(self) -> Schedule:
        seq = [self.start, self.entries_from, self.entries_until, self.square_off,
               self.swing_run, self.summary]
        if seq != sorted(seq):
            raise ValueError("schedule times must be in day order")
        return self


class Swing(_Strict):
    universe_etfs: list[str]
    regime_index: str
    safe_haven: str
    breakout_days: int
    ema_days: int
    regime_sma_days: int
    atr_days: int
    stop_atr_mult: float
    trail_atr_mult: float
    momentum_top_n: int
    results_blackout_days: int
    target_r: float
    default_p_win: float


class Contracts(_Strict):
    roll_days_before_expiry: int
    max_option_spread_pct: float
    iv_skip_percentile: float


class Execution(_Strict):
    entry_timeout_sec: float
    delivery_entry_timeout_sec: float
    entry_runaway_r: float
    stop_place_deadline_sec: float
    stop_limit_buffer_pct: float
    stop_watchdog_sec: float
    exit_aggression_pct: float
    square_off_retry_sec: float
    broker_supports_stop_orders: bool


class Regime(_Strict):
    trend_threshold: float
    range_threshold: float


class TrendOrb(_Strict):
    breakout_k: float
    partial_at_r: float
    trail_atr_mult: float
    opening_range_end: time


class VwapRevert(_Strict):
    entry_z: float
    stop_z: float


class Filters(_Strict):
    event_buffer_min: int
    vix_jump_pause: float
    stale_feed_sec: float


class MonteCarlo(_Strict):
    paths: int
    lookback_sessions: int


class VarCfg(_Strict):
    paths: int
    max_week_es: float


class Costs(_Strict):
    brokerage_fno_per_order: float
    brokerage_delivery_pct: float
    brokerage_delivery_cap: float
    brokerage_delivery_min: float
    stt_futures_sell: float
    stt_options_sell_premium: float
    stt_delivery_each_side: float
    exchange_txn_futures: float
    exchange_txn_options: float
    exchange_txn_equity: float
    sebi_fee: float
    gst: float
    stamp_futures_buy: float
    stamp_options_buy: float
    stamp_delivery_buy: float
    dp_charge_per_sell: float
    slippage_points: float


class BacktestCfg(_Strict):
    initial_capital: float
    risk_free_rate: float
    park_idle_in_liquid: bool
    liquid_yield: float
    mc_drawdown_paths: int


class WinRatePrior(_Strict):
    wins: int
    trades: int


class Secrets(BaseModel):
    angel_client_id: SecretStr = SecretStr("")
    angel_pin: SecretStr = SecretStr("")
    angel_api_key: SecretStr = SecretStr("")
    angel_api_secret: SecretStr = SecretStr("")
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_owner_chat_id: int | None = None
    confirm_word: SecretStr = SecretStr("")
    env_mode: Literal["paper", "live"] = "paper"


class Settings(_Strict):
    mode: Literal["paper", "live"]
    paper_capital: float = Field(gt=0)
    capital_usage: float = Field(gt=0, le=1)
    deposit_threshold: float = Field(ge=0)
    tiers: Tiers
    sleeves: dict[str, Sleeve]
    intraday_capital_cap: float = Field(gt=0, le=1)
    portfolio_daily_loss_limit: float = Field(gt=0, le=0.05)
    min_rr: float = Field(ge=1.0)
    max_risk_per_trade: float = Field(gt=0, le=0.01)
    risk_confirm_above: float
    daily_loss_limit: float = Field(gt=0, le=0.05)
    weekly_loss_limit: float = Field(gt=0, le=0.10)
    max_open_intraday_positions: int = Field(ge=1)
    orders_per_second: float = Field(gt=0, le=9)
    win_rate_prior: WinRatePrior
    win_rate_lookback: int
    correlation_cap: float
    schedule: Schedule
    swing: Swing
    contracts: Contracts
    execution: Execution
    regime: Regime
    trend_orb: TrendOrb
    vwap_revert: VwapRevert
    filters: Filters
    montecarlo: MonteCarlo
    var: VarCfg
    costs: Costs
    backtest: BacktestCfg
    secrets: Secrets = Field(default_factory=Secrets)
    holidays: list[date] = Field(default_factory=list)
    events: list[dict] = Field(default_factory=list)

    @field_validator("sleeves")
    @classmethod
    def _sleeves(cls, v: dict[str, Sleeve]) -> dict[str, Sleeve]:
        for name, s in v.items():
            if s.kind == "intraday" and s.risk_per_trade > 0.01:
                raise ValueError(f"{name}: intraday risk above 1%")
        return v

    @property
    def start_mode(self) -> Literal["paper"]:
        """The process always starts in paper mode, whatever the config says."""
        return "paper"


_ENV_LINE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _ENV_LINE.match(line)
        if m:
            val = m.group(2)
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
                val = val[1:-1]
            out[m.group(1)] = val
    return out


def load_secrets(env_file: Path | None = None) -> Secrets:
    env = {}
    if env_file is not None:
        env.update(read_env_file(env_file))
    env.update({k: v for k, v in os.environ.items() if k.isupper()})
    chat = env.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
    mode = env.get("MODE", "paper").strip().lower() or "paper"
    if mode not in ("paper", "live"):
        raise ValueError(f"MODE must be paper or live, got {mode!r}")
    return Secrets(
        angel_client_id=env.get("ANGEL_CLIENT_ID", ""),
        angel_pin=env.get("ANGEL_PIN", ""),
        angel_api_key=env.get("ANGEL_API_KEY", ""),
        angel_api_secret=env.get("ANGEL_API_SECRET", ""),
        telegram_bot_token=env.get("TELEGRAM_BOT_TOKEN", ""),
        telegram_owner_chat_id=int(chat) if chat else None,
        confirm_word=env.get("CONFIRM_WORD", ""),
        env_mode=mode,
    )


def load_settings(config_dir: Path | None = None, env_file: Path | None = None) -> Settings:
    config_dir = config_dir or Path(os.environ.get("NIFTYBOT_CONFIG", DEFAULT_CONFIG_DIR))
    if env_file is None:
        env_file = Path(os.environ.get("NIFTYBOT_ENV", "/opt/niftybot/.env"))
    raw = yaml.safe_load((config_dir / "settings.yaml").read_text())
    hol = config_dir / "holidays.yaml"
    if hol.exists():
        raw["holidays"] = (yaml.safe_load(hol.read_text()) or {}).get("holidays") or []
    ev = config_dir / "events.yaml"
    if ev.exists():
        raw["events"] = (yaml.safe_load(ev.read_text()) or {}).get("events") or []
    raw["secrets"] = load_secrets(env_file)
    return Settings.model_validate(raw)


def masked_dump(settings: Settings) -> dict:
    """Resolved settings as plain data with every secret masked."""
    data = settings.model_dump(mode="json", exclude={"secrets"})
    sec = {}
    for k, v in settings.secrets:
        if isinstance(v, SecretStr):
            raw = v.get_secret_value()
            sec[k] = "****" + raw[-2:] if len(raw) > 6 else ("****" if raw else "<unset>")
        elif k == "telegram_owner_chat_id":
            sec[k] = "****" if v is not None else "<unset>"
        else:
            sec[k] = v
    data["secrets"] = sec
    data["start_mode"] = settings.start_mode
    return data
