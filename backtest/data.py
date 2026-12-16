"""Candle cache: data/candles/{SYMBOL}_{interval}.parquet with a tz-aware
DatetimeIndex (IST) and columns open, high, low, close, volume."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from niftybot.clock import IST

CANDLES = Path(__file__).resolve().parents[1] / "data" / "candles"
COLS = ["open", "high", "low", "close", "volume"]


def path_for(symbol: str, interval: str, root: Path = CANDLES) -> Path:
    return root / f"{symbol}_{interval}.parquet"


def save(df: pd.DataFrame, symbol: str, interval: str, root: Path = CANDLES) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    p = path_for(symbol, interval, root)
    df[COLS].to_parquet(p)
    return p


def load(symbol: str, interval: str, root: Path = CANDLES) -> pd.DataFrame:
    df = pd.read_parquet(path_for(symbol, interval, root))
    return normalise(df)


def normalise(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [c.lower() for c in df.columns]
    if "volume" not in df:
        df["volume"] = 0.0
    idx = pd.DatetimeIndex(df.index)
    idx = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    df.index = idx
    return df[COLS].sort_index().dropna(subset=["open", "high", "low", "close"])
