"""Download SEC Form 13F data, find fund managers' big new bets, map them to tickers.

    python scripts/fund_data.py               # data sets from 2016 on
    python scripts/fund_data.py --from 2019

Needs SEC_USER_AGENT in backend/.env. Downloads about 40 files of 50-100 MB
(3-4 GB) into data/sec/form13f/ (kept, so re-runs are quick). Then looks up
tickers on OpenFIGI (optional free key: OPENFIGI_API_KEY makes it ~10x faster).
Writes data/sec/fund_holdings.parquet, data/sec/cusip_tickers.json and
data/sec/fund_universe.txt (for fetch_bars.py --file).
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter

from tradedesk.config import Settings
from tradedesk.smartmoney.figi import map_cusips
from tradedesk.smartmoney.form4 import SecDataError
from tradedesk.smartmoney.form13f import (
    INDEX_URL,
    _http_get,
    dataset_urls,
    dataset_year,
    download,
    parse_dataset,
    save_holdings,
)
from tradedesk.smartmoney.funds import best_idea_events


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--from", dest="start", type=int, default=2016)
    args = parser.parse_args()
    s = Settings()
    if not s.sec_user_agent or "@" not in s.sec_user_agent:
        print('Set SEC_USER_AGENT in backend/.env first ("TradeDesk Your Name you@example.com")')
        return 1
    base = s.data_dir / "sec"

    try:
        urls = dataset_urls(_http_get(INDEX_URL, s.sec_user_agent).decode("utf-8", "replace"))
    except Exception as exc:  # network or SEC refusal
        print(f"Could not read the SEC 13F page: {exc}")
        return 1
    urls = [u for u in urls if (dataset_year(u) or 0) >= args.start]
    print(f"{len(urls)} 13F data sets from {args.start}")
    holdings = []
    for url in urls:
        try:
            path = download(url, base / "form13f", s.sec_user_agent)
        except SecDataError as exc:
            print(f"  skipped: {exc}")
            continue
        rows = parse_dataset(path)
        holdings += rows
        print(f"  {path.name}: {len({h.accession for h in rows}):5} filings kept, {len(rows):6} positions")
    # the same report can appear in two overlapping data sets: keep one copy
    holdings = list({(h.accession, h.cusip): h for h in holdings}.values())
    save_holdings(holdings, base / "fund_holdings.parquet")

    events = best_idea_events(holdings) + best_idea_events(holdings, famous=True)
    cusips = sorted({e.cusip for e in events})
    print(f"\n{len(events)} best-idea events in {len(cusips)} stocks; looking up tickers...")
    tickers = map_cusips(
        cusips, base / "cusip_tickers.json", s.openfigi_api_key.get_secret_value(), progress=print
    )
    symbols = sorted({t for t in tickers.values() if t})
    (base / "fund_universe.txt").write_text("\n".join(symbols) + "\n")
    by_year = Counter(e.known_on.year for e in events)
    unmatched = sum(1 for t in tickers.values() if not t)
    print(f"{len(symbols)} tickers found ({unmatched} CUSIPs unmatched)")
    print("  events by year: " + "  ".join(f"{y}: {n}" for y, n in sorted(by_year.items())))
    print(f"Symbols written to {base / 'fund_universe.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
