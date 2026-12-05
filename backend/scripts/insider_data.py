"""Download SEC insider-transaction data, keep insider purchases, list cluster-buy stocks.

    python scripts/insider_data.py                  # 2016 Q1 to the latest quarter
    python scripts/insider_data.py --from 2020      # fewer years

Needs SEC_USER_AGENT in backend/.env ("TradeDesk Your Name you@example.com").
Downloads about 10 MB per quarter into data/sec/form345/ (kept, so re-runs are
quick), writes data/sec/purchases.parquet and data/sec/universe.txt (symbols
with insider cluster buys, for fetch_bars.py --file).
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date
from decimal import Decimal

from tradedesk.config import Settings
from tradedesk.smartmoney.clusters import detect_clusters
from tradedesk.smartmoney.form4 import SecDataError, download_quarter, parse_quarter, save_purchases


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--from", dest="start", type=int, default=2016, help="first year")
    args = parser.parse_args()

    settings = Settings()
    folder = settings.data_dir / "sec" / "form345"
    today = date.today()
    quarters = [(y, q) for y in range(args.start, today.year + 1) for q in (1, 2, 3, 4)
                if (y, q) < (today.year, (today.month - 1) // 3 + 1)]
    purchases = []
    for i, (y, q) in enumerate(quarters):
        try:
            path = download_quarter(y, q, folder, settings.sec_user_agent)
        except SecDataError as exc:
            if i >= len(quarters) - 2:  # the newest quarter may not be published yet
                print(f"{y}q{q}: not available yet ({exc})")
                continue
            print(f"Stopped: {exc}")
            return 1
        rows = parse_quarter(path)
        purchases += rows
        print(f"{y}q{q}: {len(rows):5} insider purchases")

    out = settings.data_dir / "sec" / "purchases.parquet"
    save_purchases(purchases, out)
    events = [e for e in detect_clusters(purchases, min_insiders=2)
              if e.known_on.year >= args.start + 1 and e.avg_price >= Decimal("5")]
    symbols = sorted({e.symbol for e in events})
    (settings.data_dir / "sec" / "universe.txt").write_text("\n".join(symbols) + "\n")
    by_year = Counter(e.known_on.year for e in events)
    print(f"\n{len(purchases)} purchases saved to {out}")
    print(f"{len(events)} cluster buys (2+ insiders, $100k+, price $5+) in {len(symbols)} stocks")
    print("  by year: " + "  ".join(f"{y}: {n}" for y, n in sorted(by_year.items())))
    print(f"Symbols written to {settings.data_dir / 'sec' / 'universe.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
