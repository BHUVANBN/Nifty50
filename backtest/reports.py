"""Backtest report: markdown summary, equity-curve PNG, trade list and equity CSVs,
and an entry in research/experiments.csv (the deflated Sharpe trial count)."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

from backtest.metrics import compute  # noqa: E402
from backtest.runner import BacktestResult  # noqa: E402
from niftybot.config import Settings  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS = ROOT / "research" / "experiments.csv"
EXP_FIELDS = ["date", "sleeve", "data", "params", "in_sample_sharpe", "out_of_sample_sharpe",
              "trades", "max_dd"]


def trial_count(sleeve: str, path: Path = EXPERIMENTS, data: str = "real") -> int:
    """Variants tried on real data for this sleeve (the deflated-Sharpe trial count)."""
    if not path.exists():
        return 0
    with path.open() as f:
        return sum(1 for r in csv.DictReader(f) if r["sleeve"] == sleeve and r["data"] == data)


def log_experiment(sleeve: str, data: str, params: dict, is_sharpe, oos_sharpe, trades: int,
                   max_dd: float, path: Path = EXPERIMENTS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=EXP_FIELDS)
        if new:
            w.writeheader()
        w.writerow({"date": date.today().isoformat(), "sleeve": sleeve, "data": data,
                    "params": json.dumps(params, sort_keys=True), "in_sample_sharpe": is_sharpe,
                    "out_of_sample_sharpe": oos_sharpe, "trades": trades,
                    "max_dd": round(max_dd, 4)})


def _params(res: BacktestResult, s: Settings) -> dict:
    if res.name.startswith("t1") or res.name.startswith("t2"):
        return s.swing.model_dump()
    return {"trend_orb": s.trend_orb.model_dump(mode="json"),
            "vwap_revert": s.vwap_revert.model_dump(), "regime": s.regime.model_dump()}


def write_report(res: BacktestResult, settings: Settings, out: str | Path,
                 synthetic: bool = False, benchmark: pd.Series | None = None,
                 log: bool | None = None, experiments_path: Path = EXPERIMENTS) -> Path:
    """Synthetic runs are never logged as experiments (they would inflate the
    deflated-Sharpe trial count)."""
    if log is None:
        log = not synthetic
    out = Path(out) / res.name
    out.mkdir(parents=True, exist_ok=True)
    capital = settings.backtest.initial_capital
    data_tag = "synthetic" if synthetic else "real"
    n_trials = trial_count(res.name, experiments_path) + (1 if log else 0)
    n_trials = max(1, n_trials)
    m = compute(res.equity, res.trades, capital, n_trials=n_trials,
                rf=settings.backtest.risk_free_rate,
                mc_paths=settings.backtest.mc_drawdown_paths, benchmark=benchmark)
    if log:
        log_experiment(res.name, data_tag, _params(res, settings), "", round(m.sharpe, 3),
                       m.trades, m.max_drawdown, experiments_path)

    res.equity.rename("equity").to_csv(out / "equity.csv")
    cols = ["id", "strategy", "symbol", "side", "qty", "entry_price", "exit_price",
            "exit_reason", "gross_pnl", "charges", "net_pnl", "r_multiple", "opened_at",
            "closed_at"]
    (res.trades[[c for c in cols if c in res.trades]] if not res.trades.empty
     else pd.DataFrame(columns=cols)).to_csv(out / "trades.csv", index=False)

    fig, ax = plt.subplots(figsize=(10, 4.5))
    ax.plot(res.equity.index, res.equity.values, label=res.name, color="#2a6fdb", lw=1.4)
    if benchmark is not None:
        b = benchmark.copy()
        b.index = pd.DatetimeIndex([pd.Timestamp(x.date()) for x in b.index])
        b = b.reindex(res.equity.index).ffill().dropna()
        if len(b):
            ax.plot(b.index, b / b.iloc[0] * capital, label="Buy & hold NIFTYBEES",
                    color="#999999", lw=1.0)
    ax.set_title(("SYNTHETIC DATA — " if synthetic else "") + f"{res.name} equity (₹)")
    ax.grid(alpha=0.3)
    ax.legend(loc="upper left")
    fig.tight_layout()
    fig.savefig(out / "equity.png", dpi=110)
    plt.close(fig)

    lines = []
    if synthetic:
        lines += ["> **SYNTHETIC DATA.** This run proves the pipeline only. It says nothing "
                  "about whether the strategy has an edge.", ""]
    lines += [f"# Backtest report — {res.name}", "",
              f"Period {m.start} → {m.end} · initial capital ₹{capital:,.0f} · "
              f"data: {data_tag}", "",
              "| Metric | Value |", "| --- | --- |",
              f"| Trades | {m.trades} |",
              f"| Win rate | {m.win_rate:.1%} |",
              f"| Expectancy per trade | ₹{m.expectancy_rs:,.0f} ({m.avg_r:+.2f} R) |",
              f"| Net P&L | ₹{m.net_pnl:,.0f} |",
              f"| Total return / CAGR | {m.total_return:.1%} / {m.cagr:.1%} |",
              f"| Sharpe (excess of {settings.backtest.risk_free_rate:.1%}) | {m.sharpe:.2f} |",
              f"| Max drawdown | {m.max_drawdown:.1%} |",
              f"| Deflated Sharpe (P[true SR > best of {m.n_trials} trials]) | "
              f"{m.deflated_sharpe_prob:.2f} (excess {m.deflated_sharpe_excess:+.2f}) |",
              f"| Monte Carlo 95th-pct drawdown (trade reshuffle) | {m.mc_dd_p95:.1%} |"]
    if m.benchmark_return is not None:
        lines.append(f"| Benchmark: buy & hold NIFTYBEES | {m.benchmark_return:.1%} |")
    lines += [f"| Signals / rejected | {res.signals} / {sum(res.rejects.values())} |",
              f"| Kill-switch halts | {res.halts} |", "",
              "![equity](equity.png)", "", "## Rejected signals by reason", ""]
    lines += [f"- {k or '(none)'}: {v}" for k, v in res.rejects.most_common()] or ["- none"]
    lines += ["", "## Notes", ""] + [f"- {n}" for n in res.notes]
    lines += ["", "Files: `trades.csv` (trade list), `equity.csv`, `equity.png`."]
    (out / "report.md").write_text("\n".join(lines) + "\n")
    (out / "metrics.json").write_text(json.dumps(m.as_dict(), indent=2))
    return out
