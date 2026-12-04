"""Show upcoming earnings dates as the risk engine sees them.

    python scripts/earnings.py AAPL MSFT NVDA

Needs FINNHUB_API_KEY in backend/.env (free at https://finnhub.io/register).
Results are cached for the day in data/earnings/finnhub.json.
"""

from __future__ import annotations

import argparse
import logging
import sys

from tradedesk.config import RiskLimits, Settings
from tradedesk.core.clock import Clock
from tradedesk.data.earnings import FinnhubEarnings
from tradedesk.data.sources import MarketDataError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("symbols", nargs="+")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)

    settings, limits, clock = Settings(), RiskLimits(), Clock()
    try:
        calendar = FinnhubEarnings(settings.finnhub_api_key.get_secret_value(), settings.data_dir, clock)
    except MarketDataError as exc:
        print(f"{exc}. Add FINNHUB_API_KEY=... to backend/.env")
        return 1

    today = clock.trading_day()
    print(f"Today (New York): {today}   blackout: {limits.earnings_blackout_days} days\n")
    problems = 0
    for symbol in args.symbols:
        found = calendar.lookup(symbol, today)
        flag = ""
        if found.next_date is not None:
            days = (found.next_date - today).days
            flag = f"  in {days} days" + ("  << BLACKOUT: new entries blocked" if days <=
                                          limits.earnings_blackout_days else "")
        elif not found.known:
            problems += 1
        print(f"{found.symbol:6} {found.describe()}{flag}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
