# NiftyBot

Single-user automated trading service for Indian index markets. **Paper mode by
default.** The build spec is `docs/SPEC.md`; hard constraints are in `CLAUDE.md`;
broker facts checked so far are in `docs/VERIFICATION.md`.

```
uv sync
uv run pytest -q
uv run python -m niftybot --check --env-file /dev/null
uv run python -m backtest.runner swing --synthetic         # pipeline demo
uv run python -m backtest.runner intraday --synthetic
uv run python -m niftybot --telegram-smoke 120 --env-file .env   # M2 check on a dev machine
```

Real-data backtests read `data/candles/{SYMBOL}_{interval}.parquet`:
`NIFTYBEES/BANKBEES/GOLDBEES/LIQUIDBEES_1d`, `NIFTY-FUT_5m` and `INDIAVIX_1d`.
