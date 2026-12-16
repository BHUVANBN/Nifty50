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
    args = p.parse_args(argv)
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


if __name__ == "__main__":
    raise SystemExit(main())
