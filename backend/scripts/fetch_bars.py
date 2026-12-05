"""Download price history into the local bar store and check its quality.

    python scripts/fetch_bars.py AAPL MSFT                       # IBKR daily, last 10 years / since last run
    python scripts/fetch_bars.py AAPL --interval 1h              # IBKR hourly, last year
    python scripts/fetch_bars.py AAPL --source research --start 2005-01-01   # Tiingo adjusted daily
    python scripts/fetch_bars.py --check AAPL                    # re-check what is stored, no download

IBKR needs IB Gateway running and logged in to the PAPER account; this script
connects read-only. The research source needs TIINGO_API_KEY in backend/.env.
Bars are saved under data/bars/{source}/{interval}/{SYMBOL}.parquet.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from tradedesk.api.container import build_container
from tradedesk.config import BrokerKind, Settings
from tradedesk.data.sources import INTERVALS, SOURCE_IBKR, SOURCE_RESEARCH


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("symbols", nargs="*")
    parser.add_argument("--file", type=Path, help="text file with one symbol per line")
    parser.add_argument("--source", choices=[SOURCE_IBKR, SOURCE_RESEARCH], default=SOURCE_IBKR)
    parser.add_argument("--interval", choices=INTERVALS, default="1d")
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--check", action="store_true", help="only check stored bars")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    if args.file:
        args.symbols += [s.strip().upper() for s in args.file.read_text().split() if s.strip()]
    if not args.symbols:
        parser.error("give symbols or --file")

    settings = Settings()
    needs_ibkr = args.source == SOURCE_IBKR and not args.check
    if needs_ibkr:
        settings.broker = BrokerKind.IBKR
        settings.ibkr_client_id += 2  # don't clash with the API or the smoke test
        settings.ibkr_readonly = True  # data only
        print(f"Connecting to IB Gateway at {settings.ibkr_host}:{settings.ibkr_port} (read-only)...")
    else:
        settings.broker = BrokerKind.SIM
    c = build_container(settings=settings)
    if needs_ibkr and not c.broker.is_connected():  # type: ignore[attr-defined]
        print("Not connected. Is IB Gateway running and logged in with your PAPER user?")
        return 1
    if args.source not in c.market_data.sources and not args.check:
        print("Research source not configured: add TIINGO_API_KEY to backend/.env (free at tiingo.com).")
        return 1

    failures = 0
    for symbol in args.symbols:
        if args.check:
            report = c.market_data.check(symbol, args.interval, args.source, args.start, args.end)
            print(report.summary(limit=20))
            failures += not report.ok
        else:
            result = c.market_data.update(symbol, args.interval, args.source, args.start, args.end)
            print(result.summary())
            failures += not result.ok
    print(f"\nDone: {len(args.symbols) - failures} OK, {failures} with problems. "
          f"Files in {settings.data_dir / 'bars' / args.source / args.interval}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
