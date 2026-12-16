# NiftyBot — Automated Nifty 50 Intraday Trading App: Build Spec for Claude Code

Dec 16, 2026 · @Bhuvan

## Purpose and scope

NiftyBot is a single-user Python service that trades Indian index markets on its own with whatever capital the account holds: it reads the funds, picks the strategies that fit that capital tier, sizes every trade to a fixed risk, places the entry and stop-loss orders, and reports each action on Telegram.

**How Claude Code should use this doc**

- Build in the order of the Build milestones section; each milestone has acceptance criteria that must pass before the next starts.
- Treat strategy logic as a plug-in behind the `Strategy` interface. Everything else (capital, risk, execution, journal, notifications) is fixed infrastructure.
- Live trading stays off by default. The bot runs in paper mode until the owner sends `/go-live` on Telegram and the validation gates have passed.
- Where this doc says *verify*, check the broker's current API docs before coding; broker APIs and rules change.

**Goals**

- Detect deposits and withdrawals and resize risk automatically.
- Choose strategies by capital tier (ETF swing from ₹10,000, Nifty options and futures intraday as capital grows), each with fixed risk per trade and a minimum reward:risk of 1.5.
- Place the stop-loss immediately after every fill; square off every intraday position by 15:10 IST.
- Send a Telegram message for every trade, exit, deposit, error and a daily summary.
- Run at ₹0 per month in infrastructure and API fees.
- Improve every week through a Claude-reviewed, versioned release cycle that deploys itself after market hours.

**Non-goals**

- Forex or USDINR trading (RBI treats INR currency derivatives as hedging-only for residents).
- High-frequency trading or arbitrage.
- Naked option selling.
- Trading for anyone other than the owner or immediate family (SEBI does not allow sharing a self-built algo more widely).
- WhatsApp alerts (the Business API charges per message).

## Hard constraints

The build must stay free to run, comply with SEBI's retail algo framework (fully in force since 1 April 2026), and put risk control ahead of returns.

**Zero recurring cost**

| Need | Choice | Cost |
| --- | --- | --- |
| Broker trading API + live feed + history | Angel One SmartAPI | ₹0 |
| Server during market hours | Oracle Cloud Always Free VM (Mumbai or Hyderabad region) | ₹0 |
| Static IP | Oracle reserved public IP (one is enough) | ₹0 |
| Database | SQLite | ₹0 |
| Alerts and commands | Telegram Bot API | ₹0 |
| Code and libraries | Python 3.12 + open-source packages, GitHub and GitHub Actions | ₹0 |

Not allowed: paid data APIs, paid VMs or IPs, paid algo platforms, WhatsApp Business API. Unavoidable costs are trading charges (brokerage, STT 0.05% on futures sells, 0.15% on options, exchange fees, GST, stamp duty), demat AMC and income tax.

**Compliance (enforce in code, not by convention)**

- Orders go only from the registered static IP; the broker rejects others.
- Stay at or below 10 orders per second per exchange segment. Angel One caps at 9; the bot throttles itself to 2 per second.
- Limit orders only. Market and IOC orders are prohibited for algo orders at Angel One.
- 2FA login at the start of every trading day. The owner supplies the TOTP through Telegram each morning.
- Sessions are logged out daily (Angel One logs out at midnight); never assume a token survives overnight.
- Below 10 OPS no exchange strategy registration is needed; orders carry the broker's generic algo ID (verify whether SmartAPI needs an explicit algo-ID field).

**Risk-first defaults**

- Paper mode on start-up, always.
- Intraday sleeves: risk 0.5% per trade, daily loss limit 1.5%, weekly 4%, at most 2 trades a day and 1 open position. Swing sleeves: risk 1% per position, at most 4–6 positions. Portfolio daily loss limit 2%.
- Any mismatch between broker positions and the journal halts trading and alerts the owner.

## Setup from scratch

The owner does steps 1–6 by hand once; Claude Code automates everything after the VM exists.

1. **Open a broker account.** Open an Angel One demat and trading account (free) and complete e-KYC. Activate the F&O segment, which needs income proof (bank statement or ITR). Fund it only after paper trading passes.
2. **Enable 2FA.** Turn on TOTP in the Angel One app and keep the authenticator on your phone. The bot asks for the 6-digit code on Telegram each morning.
3. **Create the server.** Sign up for Oracle Cloud Free Tier with a credit card (or a debit card that works like one; RuPay, prepaid and virtual cards are rejected). In the Mumbai or Hyderabad region create an Always Free VM: Ampere A1 (2 OCPU, 12 GB) if capacity allows, else the AMD micro shape. Ubuntu 24.04, SSH key login only.
4. **Reserve a static IP.** In Oracle networking, create one reserved public IPv4 and attach it to the VM. Note the address.
5. **Get SmartAPI keys.** Register at smartapi.angelone.in with your Angel One client ID. Create a Trading API app and register the reserved IP as its primary static IP. Save the API key and secret.
6. **Create the Telegram bot.** Message @BotFather, run `/newbot`, save the token. Send the bot one message and read your chat ID from the getUpdates call. The bot must answer only this chat ID.
7. **Create the repo.** A private GitHub repo named `niftybot`. Claude Code builds here. Add two deploy keys: a read-only key the VM uses to pull releases, and a write key that branch protection limits to the reports branch, which the bot uses to push its weekly report. Protect main: merges only through pull requests with green CI.
8. **Store secrets on the VM only.** Put them in `/opt/niftybot/.env` with mode 600, never in git.

```
ANGEL_CLIENT_ID=
ANGEL_PIN=
ANGEL_API_KEY=
ANGEL_API_SECRET=
TELEGRAM_BOT_TOKEN=
TELEGRAM_OWNER_CHAT_ID=
MODE=paper
```

Do not store the TOTP seed for unattended login unless Angel One confirms in writing that this meets the daily 2FA rule.

## System architecture

NiftyBot is one asyncio Python process on the VM; a signal becomes an order only after the risk engine approves it.

*Diagram: Every signal passes the risk engine before an order reaches the broker (NiftyBot architecture · 11 modules, one order path)*

The Capital Manager turns live funds into the risk budget, every action is written to the journal, and Telegram carries alerts out and commands in.

- **Process model:** a single process with an in-process event bus (`TickEvent`, `BarEvent`, `SignalEvent`, `OrderEvent`, `FillEvent`, `AlertEvent`). No queues or microservices; one VM is enough.
- **One code path, three brokers:** live (`AngelBroker`), paper (`PaperBroker`) and backtest (`BacktestBroker`) share all strategy, risk and execution code.
- **Protective orders live at the broker:** once a stop order is placed, a bot crash or feed outage does not leave the position unprotected. If Angel One accepts no stop orders from algos, the bot-side watchdog is the stop, so the systemd unit restarts the bot within 10 seconds and it flattens any unconfirmed position on start.

## Capital tiers and strategy portfolio

The bot trades any account size by matching strategies to capital: at ₹10,000 it runs ETF swing trades, and it unlocks Nifty options and then futures intraday only when one lot fits the risk rules.

| Tier | Tradable capital | Sleeves trading real money | Instruments | Why |
| --- | --- | --- | --- | --- |
| T1 | Under ₹1 lakh | ETF trend swing | Nifty 50, Bank Nifty, gold and liquid ETFs, delivery | Any quantity works; intraday costs would eat small targets |
| T2 | ₹1–2 lakh | T1 + stock momentum swing | + the 20–30 most liquid Nifty 100 stocks, delivery | Enough to hold 4–6 positions at 1% risk each |
| T3 | ₹2–6.5 lakh | T2 + intraday options | + Nifty monthly options (`OPT_ITM`), 1 lot | One lot fits the 1% risk rule |
| T4 | Over ₹6.5 lakh | T3 + intraday futures | + Nifty current-month future (`FUT`) | One lot fits the 0.5% risk rule |

**Why small capital swings instead of trading intraday:** at ₹10,000 a ₹20 intraday order is 0.2% of capital each way, so costs swallow most of a small target. Delivery trades pay no brokerage at Angel One (verify the current rate card), only 0.1% STT each side and about ₹13 per sell in depository charges, and they hold for days or weeks, so costs are a small share of each move.

**Sleeve rules**

- Each sleeve has its own risk budget, loss limits and journal tag. Intraday sleeves together use at most 40% of capital; swing sleeves use the rest.
- Portfolio-level daily loss limit 2%; hitting it halts every sleeve for the day.
- Every sleeve of every tier always runs in paper mode as well, so a higher tier already has a track record when capital reaches it.
- A sleeve trades real money only after it has passed the validation gates on its own.

**Moving between tiers**

- Promote when capital stays above the next threshold plus 10% for 10 trading days and that tier's sleeve has passed validation.
- Demote at once when capital falls below the current threshold. Open swing positions keep their stops; new trades use the lower tier's rules.
- Every tier change goes to Telegram with the old and new tier and the sleeves now live.

**T1 and T2 swing strategy (daily bars, run at 15:20)**

1. Regime filter: trade only while Nifty 50 closes above its 200-day average; otherwise hold the liquid ETF.
2. Entry: close above the 20-day high and above the 50-day EMA. In T2, stocks must also rank in the top 15 by 6- and 12-month volatility-adjusted momentum; skip stocks with results due within 5 days.
3. Stop at 2 × daily ATR(14) below entry; trail at 3 × ATR; exit on a close below the 50-day EMA.
4. Size: 1% of capital at risk per position, at most 4 positions in T1 and 6 in T2.
5. Orders: delivery (CNC) limit orders near the close; the stop is a broker GTT order placed right after the fill.

No tier promises a return. Each sleeve is compared with simply holding a Nifty 50 ETF, and a sleeve that trails it after costs and tax over 12 months is switched off.

## Module specs

Each module is a Python package with one clear job; modules talk through typed dataclasses and an in-process event bus, never through shared globals.

### broker — broker adapter

- An abstract `Broker` class with methods: `login(totp)`, `funds()`, `positions()`, `orders()`, `place_limit(...)`, `place_stop(...)`, `modify(...)`, `cancel(...)`, `history(symbol, interval, start, end)`, `subscribe(tokens, on_tick)`.
- `AngelBroker` implements it with the `smartapi-python` SDK; `PaperBroker` implements it by simulating fills against live ticks (fill when the limit price is touched, plus 1 point of slippage).
- A global throttle of 2 orders per second and retries with backoff on network errors only, never on rejections.
- Keep the adapter thin so a second broker (Dhan, Zerodha) can be added later. Verify SmartAPI method names (funds come from the RMS limit call) against current docs.

### market\_data — live feed and candles

- Subscribe over the WebSocket to Nifty 50 spot, the current-month Nifty future, India VIX and the top 10 Nifty constituents by weight.
- Build 1-minute and 5-minute candles in memory; compute VWAP from the current-month future (the spot index has no traded volume), ATR(14) on 5-minute bars, opening range (9:15–9:45) and heavyweight breadth.
- Detect a stale feed (no tick for 30 seconds in market hours): pause new entries and alert.

**Contract handling:** read lot size, tick size and instrument tokens from the SmartAPI instrument master every morning, never from code. Roll to the next-month future 3 trading days before expiry, when liquidity moves.

### context — slow inputs

- Before the open: overnight US index futures and Asian indices, crude, USD/INR (yfinance, delayed is fine), yesterday's FII/DII and participant-wise open interest (NSE end-of-day files).
- Event calendar (RBI policy, Fed, US CPI and NFP, Union Budget, expiry days) from a YAML file the owner updates monthly, plus RSS headlines for a news-shock veto in v2.

### capital — Capital Manager

- Poll `funds()` after the morning login and after the 15:35 reconciliation, when the account is flat.
- Compare only when flat (no open positions or working orders), using the broker's net cash figure, not available margin, which moves with open positions and mark-to-market. Expected cash = last flat cash + realised P&L − charges from the journal; a gap larger than ₹100 is a deposit (positive) or withdrawal (negative). Record it and send a Telegram message.
- Tradable capital = available funds × `capital_usage` (default 0.8). In paper mode it comes from paper\_capital in config instead.

### strategy — the black box

```python
@dataclass
class Signal:
    strategy: str            # e.g. "trend_orb"
    instrument: str          # broker symbol
    side: Literal["BUY", "SELL"]
    entry: float             # limit price
    stop: float
    target: float
    p_win: float             # shrunk win rate (risk engine, check 2)
    reason: str              # one line for the alert
    product: Literal["INTRADAY", "DELIVERY"]
    sleeve: str              # e.g. "t1_etf_swing", "t3_options"

class Strategy(Protocol):
    name: str
    timeframe: str           # "5m" intraday or "1d" swing
    min_tier: int            # lowest tier allowed to trade it live
    def on_bar(self, ctx: MarketContext) -> Signal | None: ...
```

The swing sleeves for tiers 1 and 2 are specified in the capital tiers section. The intraday sleeves (tiers 3 and 4) ship three parts. They are the defaults; the owner may swap them.

1. **Regime classifier (9:45).** A logistic regression giving P(trend day) from: gap ÷ ATR, opening-range width ÷ ATR, VIX level and change, overnight global return, heavyweight breadth, change in put-call ratio. P ≥ 0.6 → trend mode; P ≤ 0.4 → range mode; otherwise no trades today. Training label: a trend day closes beyond the opening range by more than 1 × daily ATR(14) in the breakout's direction; every other day is a range day. Refit only at the quarterly review, never on data after the test cut-off.
2. **Trend mode — opening-range breakout.** Enter when price closes a 5-minute bar beyond the opening-range high or low by k × σ(5-minute returns), on the same side of VWAP, with breadth agreeing. Stop at the closer of the range midpoint and VWAP. Take half at 1.5R and trail the rest by 2 × ATR(5-minute). The signal's target is that first take-profit at 1.5R, so the R:R check is never flattered by the trail.
3. **Range mode — VWAP reversion.** z = (price − VWAP) ÷ σ\_intraday. Fade when |z| > 2, only with VIX below its 20-day mean and price between the largest call and put open-interest strikes. Stop at |z| = 3; target VWAP.

Filters for all modes: no entries before 9:45 or after 14:45, none within 30 minutes of a listed event, none on RBI or budget days, pause after an intraday VIX jump above 8%.

### risk — Risk Engine

Every signal passes these checks in order; the first failure rejects it with a logged reason.

1. Reward:risk = |target − entry| ÷ |entry − stop| ≥ `min_rr` (1.5).
2. Expected value = p\_win × reward − (1 − p\_win) × risk − estimated costs > 0, where p\_win = (wins + 10) ÷ (trades + 20) over the setup's last 100 paper or live trades, starting from the out-of-sample backtest count. Shrinking toward 50% stops a lucky streak from inflating confidence.
3. Daily and weekly loss limits not hit; trades today < `max_trades_per_day`; no open position.
4. Quantity = floor((tradable capital × `risk_per_trade`) ÷ (|entry − stop| × point value × lot size)) lots, minimum 1. If 1 lot already exceeds the risk budget, reject. Cash-market ETFs and stocks have a lot size of 1, so they always size.
5. Margin check: required margin ≤ available funds.

**Additional checks**

- **Pre-trade Monte Carlo (intraday sleeves).** Resample the last 60 sessions' 5-minute returns from the same time of day (block bootstrap, 10,000 paths, seed fixed per signal) up to 15:10. Estimate P(target first), P(stop first) and P(still open). Expected value uses the lower of this target-first rate and the shrunk p\_win; reject when P(stop first) exceeds P(target first). At 10,000 paths the standard error is about 0.5 percentage points.
- **Correlation cap.** Positions whose 60-day return correlation exceeds 0.7 count as one exposure for risk limits (for example NIFTYBEES with BANKBEES, or a Nifty option alongside NIFTYBEES).
- **Portfolio VaR.** Every night, simulate open and planned positions 10,000 times over 1 day and 1 week; record 95% VaR and expected shortfall. Block new swing entries while 1-week expected shortfall exceeds 6% of capital.
- **No goal-chasing.** Risk per trade never rises after losses or to reach a profit target; no averaging down. `/risk` changes are accepted only outside market hours, at most once a week, and appear in the weekly report.

The intraday instrument follows the tier: `FUT` (Nifty current-month future) or `OPT_ITM` (one strike in-the-money monthly option, quantity scaled by delta so the rupee risk matches). Options use the option's own price for entry and stop, derived from the underlying levels through delta and re-checked against the risk budget.

Options are skipped when the bid-ask spread exceeds 0.3% of the premium. Before every option buy the bot computes implied volatility from the live price with Black-Scholes (Nifty options are European-style) and skips the buy when that IV sits in the top 20% of its 1-year range; daily IV history is built from NSE's end-of-day option prices.

**Minimum capital** (approximate, at a 50-point Nifty stop and lot size 65; verify margins and premiums at Angel One)

| Mode | Rupee risk per lot | Capital at 0.5% risk | Capital at 1% risk | Cash blocked per lot |
| --- | --- | --- | --- | --- |
| `FUT` | 50 × 65 = ₹3,250 | ₹6.5 lakh | ₹3.25 lakh | About ₹2 lakh margin |
| `OPT_ITM` (delta about 0.65) | About 33 × 65 = ₹2,100 | ₹4.2 lakh | ₹2.1 lakh | About ₹20,000–40,000 premium |

These thresholds set tiers 3 and 4. Below them the intraday sleeves run only in paper mode while the swing sleeves trade real money; the bot never trades an oversized lot.

### execution — order lifecycle

1. Place the entry as a limit order at the signal price; cancel it if unfilled after 3 minutes or if price runs 0.5R past it.
2. On fill (full or partial), place the stop-loss order for the filled quantity within 2 seconds. Use a stop-loss-limit order with its limit 0.3% beyond the trigger. A watchdog checks every second: if price trades through the trigger and the stop is still open after 5 seconds, or the stop order is rejected, it cancels the stop, exits with an aggressive limit order and alerts. If Angel One accepts no stop orders from algos, the watchdog is the stop.
3. Manage targets and the trailing stop by modifying the stop order.
4. At 15:10 cancel open orders and close all positions with limit orders priced through the market; retry every 10 seconds until flat. This beats the broker's own intraday auto-square-off, which charges a fee (verify Angel One's cut-off time).
5. Reconcile broker positions and orders with the journal every minute.

**Delivery (swing) positions** skip the 15:10 square-off. Their stop is a broker GTT order placed right after the fill and moved after each daily run; every morning the bot checks that each holding has its GTT and re-creates any that is missing.

### journal — the record

SQLite file holding every signal (taken or rejected), order, fill, exit, cash movement and daily summary. It is the single source of truth for P&L and for the Capital Manager.

### notifier — Telegram

Sends the messages in the Telegram section and handles commands. Answers only the owner's chat ID; ignores everything else.

### scheduler — the trading day

| Time (IST) | Action |
| --- | --- |
| 08:45 | Start service, load context, ask for TOTP on Telegram |
| 09:00 | Read funds (login already done on TOTP receipt), send the morning brief |
| 09:15 | Subscribe to the feed, build the opening range |
| 09:45 | Classify the regime, enable entries |
| 14:45 | Stop new entries |
| 15:10 | Square off everything |
| 15:20 | Run the daily swing sleeves; place delivery orders and GTT stops |
| 15:35 | Reconcile, send the daily summary, log out |
| 16:00 | Stop the service |

A TOTP code is valid for about 30 seconds, so the bot logs in the moment the code arrives, deletes the Telegram message and never writes the code to logs. No TOTP by 09:30 means no trading today; the bot says so and stays idle. Holidays come from the NSE holiday list in config.

### killswitch — safety

`/kill` on Telegram, a breached loss limit, or a reconciliation mismatch all trigger the same routine: cancel every open order, close every position with limit orders, set the state to HALTED. Only `/resume` from the owner clears it, and not before the next trading day after a daily-limit halt, or the next week after a weekly-limit halt. On restart after a crash, the bot first reconciles and flattens any position whose stop it cannot confirm at the broker.

## Telegram notifications and commands

Every trade alert carries the instrument, side, quantity, entry, stop, target, reward:risk, rupee risk, % of capital, expected value and estimated costs; paper-mode messages start with `[PAPER]`.

**Trade placed**

```
[PAPER] TRADE PLACED — NIFTY DEC FUT
Strategy: trend_orb (P(trend) 0.68)
BUY 65 @ 25,840 limit (filled 65)
Stop: 25,790 (-50 pts = -₹3,250)
Target: 25,915 (+75 pts = +₹4,875)
R:R 1.5 | Risk 0.5% of capital
Monte Carlo: target first 55% | stop first 37% | open 8%
Expected value: +₹795 (p_win 0.52, the lower estimate)
Est. costs: ₹180 | Order ID 2612...
```

**Other messages**

| Event | Content |
| --- | --- |
| Morning brief (09:00) | Funds, tradable capital, risk per trade, today's events, overnight global moves |
| TOTP request (08:45) | "Reply with today's Angel One TOTP" |
| Regime (09:45) | P(trend), mode chosen or "no trades today" and why |
| Signal rejected | Strategy, reason (R:R, EV, limits, margin) |
| Exit | Result in ₹ and in R, exit reason (target, stop, trail, time, kill) |
| Deposit or withdrawal | Amount, new tradable capital, new risk per trade |
| Alert | Order rejected, stop not placed, feed stale, reconciliation mismatch, loss limit hit |
| Daily summary (15:35) | Trades, gross and net P&L, charges, win rate, capital, drawdown from peak |
| Weekly report (Friday 15:40) | Week's P&L, expectancy, max drawdown, live vs backtest comparison, Monte Carlo calibration, 95% VaR and expected shortfall; also committed to the repo for the weekly review |

**Commands (owner chat ID only)**

| Command | Effect |
| --- | --- |
| `/status` | Mode, state, capital, today's P&L, open position |
| `/positions` | Open positions and working orders |
| `/pause` / `/resume` | Stop or allow new entries; open trades keep their stops |
| `/kill` | Cancel all orders, close all positions, halt |
| `/report day` or `/report week` | Summary on demand |
| `/risk 0.5` | Set risk per trade in %, capped at 1.0 |
| `/go-live` / `/paper` | Switch mode; `/go-live` asks for a confirmation word |
| A 6-digit number | Treated as the day's TOTP when one is expected |

Turn on Telegram two-step verification: anyone holding your Telegram session can command the bot. `/go-live` and `/risk` above 0.5 require a confirmation word set in `.env`.

## Data sources and storage

All trading decisions use the broker's live feed; free delayed or end-of-day sources serve only as context filters and for backtests.

| Data | Source | Latency | Used for |
| --- | --- | --- | --- |
| Nifty spot, future, VIX, top-10 stocks | SmartAPI WebSocket | Live | Signals, VWAP, breadth, stops |
| Option chain prices and open interest | SmartAPI quotes | Live (poll every 60 s) | PCR, OI strikes, option pricing |
| Intraday and daily candles | SmartAPI historical API | Archive | Backtests, ATR, warm-up |
| Daily F&O and cash bhavcopy | NSE archive files | End of day | Backtests, option history |
| FII/DII flows, participant-wise OI | NSE reports | End of day | Regime features |
| US futures, Asian indices, crude, USD/INR | yfinance | \~15 min delay | Pre-open context |
| Events | `config/events.yaml` (owner-maintained) | Scheduled | Event filter |
| Headlines (v2) | RSS: ET Markets, Moneycontrol, RBI, SEBI | Near-live | News-shock veto |

Do not scrape the NSE website pages; use its downloadable archive files and respect their terms. Verify how far back SmartAPI serves 5-minute history; the backtest needs at least 2 years.

**SQLite schema (`data/niftybot.db`)**

| Table | Key columns |
| --- | --- |
| `signals` | id, ts, strategy, instrument, side, entry, stop, target, p\_win, rr, ev, taken, reject\_reason |
| `orders` | id, signal\_id, broker\_order\_id, kind (entry/stop/target/exit), side, qty, limit\_price, status, ts\_placed, ts\_updated |
| `fills` | id, order\_id, qty, price, ts |
| `trades` | id, signal\_id, qty, entry\_price, exit\_price, exit\_reason, gross\_pnl, charges, net\_pnl, r\_multiple, opened\_at, closed\_at |
| `cash_events` | id, ts, kind (deposit/withdrawal/charge), amount, balance\_after |
| `daily_summary` | date, trades, net\_pnl, win\_rate, capital\_eod, peak\_capital, drawdown |
| `state` | key, value (mode, halted flag, last balance, last TOTP date) |

Candles are cached as Parquet files under `data/candles/` by symbol and interval.

## Backtesting and validation gates

No real money moves until the strategy passes all four gates in order; failing any gate means back to research, not to live.

**Backtester requirements**

- Event-driven, bar by bar on 5-minute data, reusing the exact `Strategy`, `RiskEngine` and order logic the live bot uses (one code path, two brokers: `BacktestBroker`, `PaperBroker`).
- Costs per trade: brokerage ₹20 per order, STT 0.05% of sell value for futures (0.15% of premium for options), exchange fees, GST 18% on brokerage and fees, stamp duty, plus 1–2 points of slippage each side.
- No look-ahead: a signal on a bar's close fills at the next bar at the limit price or not at all.
- Lot size, margin and holidays as they were on each date.

Option mode cannot be backtested intraday on free data, because NSE publishes option prices only at end of day. v1 is validated on the Nifty future; `OPT_ITM` goes live only after passing paper trading on its own, with its real slippage measured.

**Gates**

1. **In-sample fit.** Fit the regime model and pick parameters inside each walk-forward training window only.
2. **Out-of-sample test** on rolling walk-forward windows: fit on 2 years, test on the next 6 months, step forward 6 months, at least 5 windows, and most windows must pass. The latest 6 months stay untouched until the final check. Pass: net expectancy > 0 after costs, Sharpe ratio > 1, maximum drawdown < 15%, at least 100 trades.
3. **Robustness.** Deflated Sharpe ratio still positive after counting every variant tried; a parameter sweep shows a stable plateau, not one lucky value; a Monte Carlo reshuffle of trades gives a 95th-percentile drawdown under 25%. Live loss limits and tier thresholds are then scaled by that drawdown divided by the backtest drawdown whenever the ratio exceeds 1.
4. **Paper trading** for 2–3 months on the VM. Pass: live win rate, average R and slippage within the backtest's expected range; zero unhandled errors in the last 4 weeks.

Every variant tested is logged in `research/experiments.csv` (date, parameters, in-sample and out-of-sample Sharpe). The deflated Sharpe ratio uses that count, so tuning many variants cannot sneak a lucky one through.

Each sleeve passes the gates on its own. The swing sleeves use daily data back to 2015, so they are tested across full cycles including the 2020 crash and the 2022 drawdown; they are built and validated first because they are what trades at small capital.

**After going live**

- Start with 1 lot (or the smallest option quantity).
- Scale up only after 3 months of live results that match the backtest.
- Stop and return to research if live drawdown exceeds 1.5 × the worst backtest drawdown.
- Benchmark: holding a Nifty 50 ETF over the same period. A bot that cannot beat it after costs and tax over 12 months gets switched off.

## Repo layout, stack and config

Python 3.12 with asyncio, managed by `uv`; every tunable number lives in `config/settings.yaml`, never in code.

**Stack:** `smartapi-python`, `pyotp` (tests only), `websockets`, `pandas`, `numpy`, `scikit-learn` (regime model), `pyarrow`, `python-telegram-bot`, `pydantic` (config and dataclasses), `SQLAlchemy` + SQLite, `APScheduler`, `yfinance`, `structlog`, `pytest`.

```
niftybot/
  .claude/skills/        # weekly-review, backtest, explain-trade, release
  .github/workflows/     # ci.yml (tests, regression, gates), release.yml
  config/
    settings.yaml        # risk, tiers, schedule, strategy params
    events.yaml          # event calendar
    holidays.yaml        # NSE trading holidays
  src/niftybot/
    broker/              # base.py, angel.py, paper.py, backtest.py
    market_data/         # feed.py, candles.py, indicators.py
    context/             # globals.py, nse_eod.py, events.py, news.py
    capital/             # manager.py, tiers.py
    strategy/            # base.py, regime.py, trend_orb.py, vwap_revert.py, swing_etf.py, swing_stock.py
    risk/                # engine.py, costs.py, montecarlo.py, var.py, options_iv.py
    execution/           # orders.py, watchdog.py, gtt.py, reconcile.py
    journal/             # models.py, repo.py, migrations/
    notifier/            # telegram.py, templates.py
    reporting/           # weekly.py (writes reports/YYYY-Www.md)
    scheduler/           # day.py
    killswitch.py
    main.py              # wires modules, runs the day
  backtest/              # runner.py, walkforward.py, montecarlo.py, sensitivity.py, reports.py
  research/              # notebooks, experiments.csv, backlog ideas
  reports/               # weekly reports (pushed by the bot to the reports branch)
  reviews/               # Claude's weekly reviews
  tests/                 # unit + integration with PaperBroker
  deploy/                # niftybot.service, update.timer, update.sh, setup_vm.sh
  CHANGELOG.md
  data/                  # db + candle cache (gitignored)
```

**`config/settings.yaml` (defaults)**

```yaml
mode: paper                 # paper | live (per sleeve live flags below)
paper_capital: 500000       # virtual rupees in paper mode
capital_usage: 0.8
tiers:                      # tradable-capital thresholds in rupees
  t2: 100000
  t3: 200000
  t4: 650000
  promote_buffer: 0.10
  promote_days: 10
sleeves:
  t1_etf_swing:   {live: false, risk_per_trade: 0.01, max_positions: 4}
  t2_stock_swing: {live: false, risk_per_trade: 0.01, max_positions: 6}
  t3_options:     {live: false, risk_per_trade: 0.01, max_trades_per_day: 2}
  t4_futures:     {live: false, risk_per_trade: 0.005, max_trades_per_day: 2}
intraday_capital_cap: 0.40
portfolio_daily_loss_limit: 0.02
min_rr: 1.5
daily_loss_limit: 0.015     # per intraday sleeve
weekly_loss_limit: 0.04
orders_per_second: 2
win_rate_prior: {wins: 10, trades: 20}
schedule:
  start: "08:45"
  totp_deadline: "09:30"
  entries_from: "09:45"
  entries_until: "14:45"
  square_off: "15:10"
  swing_run: "15:20"
  summary: "15:35"
swing:
  universe_etfs: [NIFTYBEES, BANKBEES, GOLDBEES, LIQUIDBEES]
  breakout_days: 20
  ema_days: 50
  regime_sma_days: 200
  stop_atr_mult: 2.0
  trail_atr_mult: 3.0
  momentum_top_n: 15
  results_blackout_days: 5
contracts:
  roll_days_before_expiry: 3
  max_option_spread_pct: 0.003
execution:
  entry_timeout_sec: 180
  stop_limit_buffer_pct: 0.003
  stop_watchdog_sec: 5
regime:
  trend_threshold: 0.6
  range_threshold: 0.4
trend_orb:
  breakout_k: 0.5
  partial_at_r: 1.5
  trail_atr_mult: 2.0
vwap_revert:
  entry_z: 2.0
  stop_z: 3.0
filters:
  event_buffer_min: 30
  vix_jump_pause: 0.08
```

## Build milestones

Ten milestones, 0 to 9, each closed only when its acceptance criteria pass; the bot can trade real money only after milestone 9.

**Milestone 0: data feasibility (do this first, 1–2 days).** Log in to SmartAPI and measure how far back 5-minute history goes for the Nifty future, the spot index, India VIX and the top-10 stocks. Everything in the validation gates depends on it.

- Accept: a short report of available history per instrument. At least 2 years → proceed as written. 1–2 years → shorten the test window and extend paper trading to 4 months. Under 1 year → start recording the live feed from milestone 4 onward and validate a daily-bar strategy first, since intraday cannot be tested honestly yet.

1. **Skeleton and config.** Repo layout, `uv` project, pydantic settings loaded from YAML and `.env`, structured logging, CI running `pytest` and `ruff`.
   - Accept: `python -m niftybot --check` validates config and prints the resolved settings with secrets masked.
2. **Telegram notifier.** Templates, owner-only command router, TOTP intake.
   - Accept: `/status` replies from the dev machine; messages from any other chat ID are ignored and logged.
3. **Broker adapter + journal.** `AngelBroker` login with a Telegram-supplied TOTP, funds, positions, history; `PaperBroker`; SQLite models.
   - Accept: logs in on the VM from the static IP, prints funds, downloads 30 days of 5-minute Nifty candles, writes a paper order and fill to the journal.
4. **Market data.** WebSocket feed, candle builder, VWAP, ATR, opening range, breadth, stale-feed detection.
   - Accept: one full session recorded; candles match broker history within 0.05%; a simulated 30-second gap triggers the alert.
5. **Capital Manager.** Balance tracking and deposit/withdrawal detection.
   - Accept: unit tests cover deposit, withdrawal, P&L-only change and charges; paper mode shows a Telegram deposit alert when a test balance changes.
6. **Risk engine + execution.** All risk checks, sizing, limit entry, immediate stop placement, trailing, square-off, reconciliation, kill switch.
   - Accept: integration tests with `PaperBroker` for full fill, partial fill, stop rejection, loss-limit halt, `/kill`, the stop watchdog, crash-restart flattening and the 15:10 square-off.
7. **Strategies + backtester.** Swing sleeves for tiers 1–2 first, then the regime classifier, trend ORB, VWAP reversion, filters and tier selection; event-driven backtester sharing the live code path; cost model; reports.
   - Accept: swing sleeves backtested 2015–2026 and intraday sleeves 2023–2026, each report with equity curve, trade list, expectancy, Sharpe, drawdown, deflated Sharpe and Monte Carlo drawdown.
8. **Deployment.** VM setup script, systemd service and timer, log rotation, GitHub Actions CI, the pull-based auto-deploy with rollback, nightly SQLite backup to a private GitHub release or Oracle free object storage.
   - Accept: the VM reboots and the bot comes back by itself on the next trading day; a full paper day runs with no manual steps except the TOTP reply.
9. **Paper trading and go-live.** 2–3 months of paper trading, weekly live-vs-backtest report.
   - Accept: all four validation gates pass; the owner sends `/go-live` and confirms.

## Deployment and operations

The bot runs as a systemd service on the Oracle VM, started by a timer at 08:45 IST on trading days; the owner's only daily task is replying with the TOTP.

**VM setup (`deploy/setup_vm.sh`)**

1. Set the timezone to Asia/Kolkata and enable NTP time sync (order timing depends on it).
2. Install Python 3.12 and `uv`; create user `niftybot`; clone the repo to `/opt/niftybot`.
3. Access: SSH with keys only, password login off, fail2ban on; no other inbound ports (Telegram uses outbound polling). Optionally close port 22 entirely and reach the VM over Tailscale's free plan.
4. Install `niftybot.service` and `niftybot.timer`; enable log rotation (keep 30 days).
5. Nightly cron: back up `niftybot.db` and the logs.
6. Oracle can reclaim Always Free VMs that look idle (low CPU, network and memory use over 7 days), and this bot is light. Upgrade the account to Pay As You Go: Always Free resources stay free and idle reclaim stops applying. Add a ₹1 budget alert so any accidental paid usage is caught. Verify both points in Oracle's current Always Free policy.

**Owner's routine**

| When | Task | Time |
| --- | --- | --- |
| Each trading day, 08:45 | Reply to the bot with the TOTP | 10 s |
| Each trading day, 15:35 | Read the daily summary | 1 min |
| Weekly | Run /weekly-review in Claude Code on the weekly report | 10 min |
| Monthly | Update `events.yaml`; check the VM and broker notices | 15 min |
| Quarterly | Check shadow promotions, tier thresholds and the research backlog | 1 h |

**Updating the bot:** every change ships through the weekly review and release cycle below; nobody edits code on the VM.

## Weekly review and release cycle

Every week the bot writes a report, Claude reviews it and ships a versioned change through GitHub, and the server deploys it by itself after market hours; only changes that pass CI and the validation gates can reach real money.

*Diagram: Only fixes go straight live; strategy changes prove themselves in paper first (weekly release cycle · report to live)*

A fix (bug, infrastructure, alert) goes live at the next session; a strategy change first runs in paper beside the live version and is promoted in a later weekly review only when its results match.

**1. Weekly report (Friday 15:40, automatic)**

- The bot writes `reports/YYYY-Www.md` plus CSVs: per-sleeve P&L, expectancy, win rate, average R, slippage vs model, live vs backtest range, rejected signals by reason, pre-trade Monte Carlo calibration (predicted vs actual target-first rate), portfolio VaR and expected shortfall, errors and alerts.
- It pushes them to the `reports` branch using a deploy key that can write only to that branch, and sends the summary on Telegram.

**2. Claude review (weekend)**

- The owner opens Claude Code in the repo and runs the `/weekly-review` skill (or shares the report file).
- Claude writes `reviews/YYYY-Www.md`: rule violations, bugs, drift from the backtest, calibration, and one decision — no change, fix, or strategy change.
- Limits on Claude's changes: at most one strategy change per week; every variant is logged in `research/experiments.csv`, so the deflated Sharpe counts it; risk limits can be tightened by Claude but loosened only by the owner's own commit to `settings.yaml`.

**3. Versioning and pull request**

- Semantic versions: patch (v1.4.1) for fixes, minor (v1.5.0) for strategy changes, major (v2.0.0) for architecture.
- Claude pushes branch `weekly/YYYY-Www`, updates `CHANGELOG.md`, and opens a pull request whose description is the review summary. With CI green, Claude merges and tags the release.

**4. CI gates (GitHub Actions, free minutes for a private repo)**

- Lint, type check, unit tests, `PaperBroker` integration tests, config schema check, secret scan.
- Backtest regression on a frozen data snapshot (stored as a private release asset): unchanged sleeves must reproduce their metrics exactly.
- For a changed sleeve: the full walk-forward and robustness gates from the validation section. Any failure blocks the merge and goes back to review.

**5. Automatic deployment (pull-based)**

- A systemd timer on the VM checks GitHub for a newer release tag at 16:30 and 07:30 IST, never between 08:30 and 16:00 on trading days.
- It installs the release into `/opt/niftybot/releases/vX.Y.Z`, backs up the database, runs migrations, runs `--check` and a `PaperBroker` smoke test, switches the `current` symlink and restarts the service.
- If the health check fails, it switches the symlink back, restarts the previous version and alerts on Telegram. The last 5 releases are kept.
- Pull-based means no inbound SSH and no server credentials stored in GitHub; the VM holds a read-only deploy key.
- Telegram confirms each deploy: version, change type, what changed, and whether the change is live or shadow.

**6. Shadow and promotion**

- A strategy change deploys as a challenger running in paper next to the live champion on the same data.
- After at least 4 weeks, if the challenger's live-paper results sit within its backtest range and beat the champion, the next weekly review promotes it (a minor release that flips its live flag).

**Claude Code skills in the repo (`.claude/skills/`)**

- `weekly-review`: reads the latest report and journal, writes the review, proposes the change.
- `backtest`: runs a sleeve's backtest and gates, prints the report.
- `explain-trade`: explains any trade from the journal (signal, checks, fills, outcome).
- `release`: bumps the version, updates the changelog, opens the pull request.

## Research backlog

These ideas are hypotheses, not features: each is built in `research/`, must pass every validation gate on its own, and then enters as a shadow sleeve through the weekly cycle.

| Idea | Data (free) | Needs | Earliest tier |
| --- | --- | --- | --- |
| Index spread: Nifty vs Bank Nifty futures, trade the z-score of the hedged spread | SmartAPI history, live feed | Short selling via futures; a cointegration test every week; stop trading the pair when the test fails | T4 |
| Stock pairs: HDFC Bank vs ICICI Bank and similar | SmartAPI history, live feed | Intraday shorting or stock futures; same cointegration guard | T4 |
| Insider and bulk-deal signal: rank stocks by recent promoter buying (SEBI insider-trading disclosures) and NSE bulk and block deals | NSE daily disclosure and deal files | A filter or ranking boost for the T2 stock swing sleeve | T2 |

Pairs ideas need both legs live at once and can break without warning, so they start only at the largest tier with their own loss limit.

## Risks, open questions and disclaimer

The biggest risk is not a bug but a strategy with no real edge: SEBI found 87.7% of individual F&O traders lost money in FY26, so the validation gates decide whether this bot ever trades real money.

**Risks and mitigations**

| Risk | Mitigation |
| --- | --- |
| Strategy has no edge after costs | Out-of-sample, deflated Sharpe and paper gates; ETF benchmark kill rule |
| Stop-loss not placed after a fill | Stop within 2 s; on failure exit at once and alert |
| Broker API or rule change | Thin adapter; read broker notices monthly |
| Oracle VM reclaimed or out of capacity | Pay As You Go upgrade stops idle reclaim; setup script rebuilds in 15 min on the same reserved IP (exchanges limit static-IP changes to about once a week) |
| Feed outage mid-trade | Stop orders sit at the broker; if they cannot, the watchdog restarts and flattens |
| Gap or flash move through the stop | Intraday only, small size, loss limits |
| Secrets leak | `.env` mode 600, SSH-only access, never in git |

**Open questions to verify before coding**

- [ ] SmartAPI method names for funds (RMS limit), positions and order modify; current historical-data depth for 5-minute candles.
- [ ] Whether SmartAPI needs an explicit algo-ID field on orders for self-built algos below 10 OPS.
- [ ] Whether Angel One allows stop-loss-limit orders from algos, or only plain limit orders (then the bot must manage stops itself).
- [ ] Whether Angel One permits supplying the daily TOTP from a stored seed, or requires it typed by the owner.
- [ ] Current Nifty lot size and margin per lot at Angel One before sizing (lot size was 65 in 2026).

**Disclaimer:** this is an engineering spec, not investment advice. Trading derivatives can lose more than the risk per trade in fast markets. Confirm tax treatment (F&O profits are business income) with a chartered accountant.

## Design review log

Every major decision was challenged once; 19 were changed and 11 kept, and the reasons are recorded so later changes do not reopen settled questions.

**Changed after review**

| Decision as first written | Challenge | Fix now in the spec |
| --- | --- | --- |
| VWAP on Nifty spot | The spot index has no traded volume, so its VWAP is meaningless | VWAP from the current-month future |
| Log in at 09:00 with a TOTP sent at 08:45 | A TOTP expires in about 30 seconds | Log in the moment the code arrives; delete the message |
| Detect deposits from available funds intraday | Margin and mark-to-market move that figure | Compare net cash only when flat |
| p\_win from the backtest | In-sample rates overstate the edge and inflate EV | Shrunk rate (wins + 10) ÷ (trades + 20) on recent trades |
| Regime model with no label definition | It cannot be trained or tested | Trend day defined by close beyond range by 1 × daily ATR |
| Square-off at 15:15 | Collides with the broker's auto-square-off and its fee | 15:10, verify the broker's cut-off |
| Stop order assumed to always work | SL-limit can be skipped in a fast move; algos may be refused stop orders | Stop-limit with buffer plus a 5-second watchdog |
| No minimum capital stated | At ₹1–2 lakh no Nifty instrument fits the risk rule | Capital table; bot stays in paper below it |
| Hardcoded lot size | Lot sizes change by circular | Read the instrument master daily; roll before expiry |
| 2+ years of intraday data assumed | SmartAPI depth unknown; options history only end of day | Milestone 0 data check; validate on futures first |
| Loss-limit halts end next day | A weekly-limit breach needs a longer pause | Weekly halt lasts until next week |
| Always Free VM kept alive by use | Oracle reclaims light-use VMs | Upgrade to Pay As You Go with a ₹1 budget alert |
| SSH from the owner's IP | Home IPs change | Key-only SSH, fail2ban, optional Tailscale |
| Trade-alert EV example (₹620) | Arithmetic was wrong for 52% and 1.5R | Corrected to ₹795 |
| No record of tested variants | Deflated Sharpe needs the trial count | `research/experiments.csv` registry |
| One intraday instrument for every account | At ₹10,000 not even one Nifty option lot fits the risk rules, and intraday costs eat small targets | Capital tiers: ETF swing, then stock swing, options and futures as capital grows |
| Strategy changes only quarterly, deployed by hand | Too slow to learn from live results; manual deploys invite mistakes | Weekly Claude review, versioned releases, CI gates, pull-based auto-deploy, shadow promotion |
| Loss limits from the backtest drawdown | Reshuffled trade orders can produce drawdowns over twice the backtest's | Scale limits and tiers by the Monte Carlo 95th-percentile drawdown |
| One train/test split | A single lucky test period can pass a weak strategy | Rolling walk-forward, at least 5 windows |

**Kept after review**

| Decision | Challenge | Why it stays |
| --- | --- | --- |
| Intraday Nifty | Intraday edges are thin and HFT owns minute-level flow | Owner's choice; gates, the ETF benchmark and the daily-bar fallback cap the damage |
| Angel One SmartAPI | Zerodha is more stable | Kite Connect costs money; Angel's trading API and live feed are free |
| Python | C++ or Rust are faster | Broker round trips (20–80 ms) dwarf code time (under 1 ms) |
| Single process, SQLite | Microservices and Postgres scale better | One user, a few trades a day; fewer moving parts, fewer failures |
| Logistic regression regime model | Gradient boosting or an LLM may fit better | Fewer parameters overfit less; upgrade only if out-of-sample improves |
| Limit orders only | Market orders fill surely | Required for algo orders; the stop watchdog covers missed exits |
| 0.5% risk, 2 trades a day | Too slow to grow capital | Survival first; costs rise with every extra trade |
| Telegram, not WhatsApp | WhatsApp is more familiar | Telegram's bot API is free and two-way |
| TOTP typed daily by the owner | Full automation would be easier | The daily 2FA rule; revisit only with written broker approval |
| Paper mode by default | Slows going live | One wrong config line could otherwise trade real money |
| No per-trade approval on Telegram | A human tap would catch bad trades early | Owner's decision for full automation; paper trading, the risk engine and the kill switch carry that check |
