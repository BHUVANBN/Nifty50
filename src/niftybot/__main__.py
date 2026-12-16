"""Entry point: `python -m niftybot --check` validates config and prints it (secrets masked)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from niftybot.config import load_settings, masked_dump


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="niftybot")
    p.add_argument("--check", action="store_true", help="validate config and print it")
    p.add_argument("--config-dir", type=Path, default=None)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--telegram-smoke", type=int, metavar="SECONDS", default=None,
                   help="poll Telegram for SECONDS and answer owner commands (dev check)")
    args = p.parse_args(argv)
    if args.telegram_smoke:
        return _telegram_smoke(args)
    if args.check:
        try:
            s = load_settings(args.config_dir, args.env_file)
        except Exception as e:  # noqa: BLE001 - report any config error plainly
            print(f"CONFIG INVALID: {e}", file=sys.stderr)
            return 1
        print(json.dumps(masked_dump(s), indent=2, default=str))
        print("CONFIG OK — process will start in PAPER mode", file=sys.stderr)
        return 0
    p.print_help()
    return 2


def _telegram_smoke(args) -> int:
    """M2 acceptance on a dev machine: answers /status; ignores and logs other chats."""
    import asyncio

    from niftybot.clock import Clock
    from niftybot.logging_setup import configure
    from niftybot.notifier.router import CommandRouter
    from niftybot.notifier.telegram import PTBTransport, TelegramPoller
    from niftybot.runtime import Controller

    configure()
    s = load_settings(args.config_dir, args.env_file)
    token = s.secrets.telegram_bot_token.get_secret_value()
    if not token or s.secrets.telegram_owner_chat_id is None:
        print("TELEGRAM_BOT_TOKEN and TELEGRAM_OWNER_CHAT_ID must be set", file=sys.stderr)
        return 1
    ctl = Controller(s, Clock())
    router = CommandRouter(s.secrets.telegram_owner_chat_id, ctl,
                           s.secrets.confirm_word.get_secret_value(),
                           s.risk_confirm_above, s.max_risk_per_trade)
    poller = TelegramPoller(PTBTransport(token), router)

    async def run() -> None:
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(args.telegram_smoke, stop.set)
        await poller.run(stop)

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
