"""Regime classifier (09:45): logistic regression for P(trend day).

Features: gap ÷ ATR, opening-range width ÷ ATR, VIX level and change, overnight
global return, heavyweight breadth, change in put-call ratio. Missing inputs are
imputed at the training mean (i.e. contribute nothing).
Label: a trend day closes beyond the opening range by more than 1 × daily ATR(14)
in the breakout's direction.
"""

from __future__ import annotations

import pickle
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

FEATURES = ["gap_atr", "orw_atr", "vix", "vix_chg", "global_ret", "breadth", "pcr_chg"]


def trend_label(close: float, or_high: float, or_low: float, daily_atr: float) -> int:
    return int(close > or_high + daily_atr or close < or_low - daily_atr)


@dataclass
class RegimeModel:
    pipe: object | None = None
    means: dict | None = None
    used: list[str] | None = None

    def fit(self, X: pd.DataFrame, y: pd.Series) -> RegimeModel:
        used = [c for c in FEATURES if c in X and X[c].notna().mean() > 0.5]
        Xu = X[used].astype(float)
        self.means = Xu.mean().to_dict()
        Xu = Xu.fillna(self.means)
        if y.nunique() < 2:
            raise ValueError("training labels have one class only")
        self.pipe = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
        self.pipe.fit(Xu.values, y.values)
        self.used = used
        return self

    def p_trend(self, features: dict) -> float:
        if self.pipe is None:
            return 0.5
        row = [features.get(c, np.nan) for c in self.used]
        row = [self.means[c] if (v is None or not np.isfinite(v)) else v
               for c, v in zip(self.used, row, strict=True)]
        return float(self.pipe.predict_proba(np.array([row]))[0, 1])

    def save(self, path) -> None:
        with open(path, "wb") as f:
            pickle.dump(self, f)

    @staticmethod
    def load(path) -> RegimeModel:
        with open(path, "rb") as f:
            return pickle.load(f)


def classify(p: float, trend_threshold: float, range_threshold: float) -> str:
    if p >= trend_threshold:
        return "trend"
    if p <= range_threshold:
        return "range"
    return "none"
