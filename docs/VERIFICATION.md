# Verification log

Checks of broker and exchange facts the spec marks *verify*, done before coding
against them. Re-check each item against Angel One's own docs before going live.

## 2026-12-16

| Item | Finding | Status | How the code handles it |
| --- | --- | --- | --- |
| Static IP for algo orders | Required since 1 Apr 2026 for place, modify and cancel orders and for GTT. Historical data and WebSocket are exempt. One IPv4 per client, changeable about once a week. | Confirmed (Angel One SmartAPI pages) | Deployment (M8) |
| Market and IOC orders | Prohibited for algo orders at Angel One | Confirmed | `Broker._check_order` rejects anything but LIMIT and SL_LIMIT before it leaves the process |
| Order rate | Angel cap about 9 requests/s for place+modify+cancel; exchange 10 OPS per segment | Confirmed | Global throttle of 2/s (`orders_per_second`) |
| Stop-loss-limit orders from algos | **Not found in public docs** | OPEN, check during M3 | `execution.broker_supports_stop_orders` flag; the 1-second watchdog runs either way and is the stop when the flag is false (tested) |
| Algo-ID field on orders below 10 OPS | Not found | OPEN, check during M3 | — |
| Daily TOTP from a stored seed | Not checked; spec forbids storing it unless Angel confirms in writing | OPEN | TOTP typed on Telegram, never logged, message deleted |
| STT | 0.05% futures (sell), 0.15% options premium (sell), from 1 Apr 2026 | Confirmed (news, NSE circular of 31 Mar 2026 cited) | `config/settings.yaml → costs` |
| Nifty lot size | 65 (NSE/FAOP/70616, Oct 2025; effective from Jan 2026 expiries). No later revision found. | Confirmed | Never hard-coded; comes from the instrument master (M3) |
| Delivery brokerage | Conflicting: spec says ₹0; Angel's support page says min(₹20, 0.1%) with a ₹5 minimum since Nov 2024 | Conflicting | Conservative figure in `costs`; update once confirmed |
| Angel auto-square-off cut-off time | Not checked yet | OPEN, check during M3 | Bot squares off at 15:10 |
| SmartAPI method names, 5-minute history depth | Needs broker access | OPEN, milestone 0 / 3 | — |

Sources: angelone.in "What's changing in SmartAPI access from April 1, 2026";
smartapi.angelbroking.com/exchange-regulations; Business Standard / Business Today /
ICICI Direct on the Budget 2026 STT change; NSE lot-size revision coverage (Angel One,
Zerodha bulletin 429705); Angel One support "brokerage charges".
