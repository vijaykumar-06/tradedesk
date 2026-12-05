"""SEC Form 4 parsing, insider cluster detection and the insider_cluster strategy."""

from __future__ import annotations

import urllib.error
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from tradedesk.data.calendar import UsEquityCalendar
from tradedesk.domain.models import Bar
from tradedesk.smartmoney.clusters import detect_clusters
from tradedesk.smartmoney.form4 import (
    InsiderPurchase,
    SecDataError,
    download_quarter,
    load_purchases,
    parse_quarter,
    save_purchases,
)
from tradedesk.strategy.base import BarView
from tradedesk.strategy.insider import InsiderCluster

D = Decimal
CAL = UsEquityCalendar()


def write_zip(path: Path) -> Path:
    tables = {
        "SUBMISSION.tsv": [
            "ACCESSION_NUMBER\tFILING_DATE\tPERIOD_OF_REPORT\tDOCUMENT_TYPE\tISSUERCIK\tISSUERNAME\tISSUERTRADINGSYMBOL\tREMARKS",
            "A1\t10-JAN-2024\t08-JAN-2024\t4\t111\tAcme Inc\tacme\t",
            "A2\t12-JAN-2024\t11-JAN-2024\t4/A\t111\tAcme Inc\tACME\tsome \"quoted\" remark",
            "A3\t12-JAN-2024\t11-JAN-2024\t3\t111\tAcme Inc\tACME\t",
            "A4\t15-JAN-2024\t12-JAN-2024\t4\t222\tFund Target\tFUND\t",
        ],
        "REPORTINGOWNER.tsv": [
            "ACCESSION_NUMBER\tRPTOWNERCIK\tRPTOWNERNAME\tRPTOWNER_RELATIONSHIP\tRPTOWNER_TITLE",
            "A1\t9001\tDoe Jane\tDirector\t",
            "A2\t9002\tRoe Rich\tDirector,Officer\tChief Executive Officer",
            "A3\t9003\tNew Guy\tOfficer\tCFO",
            "A4\t9004\tBig Fund LP\tTenPercentOwner\t",
        ],
        "NONDERIV_TRANS.tsv": [
            "ACCESSION_NUMBER\tNONDERIV_TRANS_SK\tTRANS_DATE\tTRANS_CODE\tTRANS_SHARES\tTRANS_PRICEPERSHARE\tTRANS_ACQUIRED_DISP_CD",
            "A1\t1\t08-JAN-2024\tP\t1000\t50.00\tA",
            "A1\t2\t08-JAN-2024\tS\t500\t50.00\tD",
            "A1\t3\t08-JAN-2024\tA\t300\t0\tA",
            "A2\t4\t11-JAN-2024\tP\t2000\t51.00\tA",
            "A3\t5\t11-JAN-2024\tP\t100\t51.00\tA",
            "A4\t6\t12-JAN-2024\tP\t99999\t10.00\tA",
        ],
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, lines in tables.items():
            zf.writestr(name, "\n".join(lines) + "\n")
    return path


def purchase(owner: str, traded: date, filed: date, value: int, symbol="ACME", title="") -> InsiderPurchase:
    return InsiderPurchase(symbol, "111", owner, f"Owner {owner}", "director", title, traded, filed,
                           D(value) / D(50), D(50), D(value), f"acc-{owner}-{filed}")


def test_parse_keeps_form4_open_market_purchases_by_insiders(tmp_path):
    rows = parse_quarter(write_zip(tmp_path / "2024q1_form345.zip"))
    assert [(r.symbol, r.owner_cik, r.role, r.value) for r in rows] == [
        ("ACME", "9001", "director", D("50000.00")),
        ("ACME", "9002", "director+officer", D("102000.00")),
    ]
    assert rows[1].filing_date == date(2024, 1, 12) and rows[1].trans_date == date(2024, 1, 11)
    assert rows[1].title == "Chief Executive Officer"


def test_purchases_round_trip(tmp_path):
    rows = parse_quarter(write_zip(tmp_path / "q.zip"))
    save_purchases(rows, tmp_path / "p.parquet")
    assert load_purchases(tmp_path / "p.parquet") == rows
    assert load_purchases(tmp_path / "missing.parquet") == []


def test_cluster_detection():
    rows = [purchase("1", date(2024, 1, 8), date(2024, 1, 10), 50_000),
            purchase("2", date(2024, 1, 11), date(2024, 1, 12), 102_000, title="CEO"),
            purchase("3", date(2024, 1, 20), date(2024, 1, 22), 80_000)]  # inside cooldown
    (event,) = detect_clusters(rows)
    assert (event.known_on, event.insiders, event.value) == (date(2024, 1, 12), 2, D(152_000))
    assert event.has_ceo_or_cfo and event.avg_price == D(50)
    (three,) = detect_clusters(rows, min_insiders=3)  # the third buyer completes it on 22 Jan
    assert (three.known_on, three.insiders) == (date(2024, 1, 22), 3)
    assert detect_clusters(rows, min_value=D(1_000_000)) == []
    # a purchase reported long after the trade is outside the window
    late = [purchase("1", date(2023, 10, 1), date(2024, 1, 10), 500_000), rows[1]]
    assert detect_clusters(late) == []


def test_cluster_uses_only_filings_known_by_then():
    rows = [purchase("1", date(2024, 1, 8), date(2024, 1, 9), 60_000),
            purchase("2", date(2024, 1, 8), date(2024, 1, 30), 60_000)]  # filed three weeks later
    assert detect_clusters(rows) == []  # by Jan 30 the first trade is outside the 14-day window


def test_download(tmp_path):
    calls = []

    def fetch(url, ua):
        calls.append(url)
        if "structureddata" in url:
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        return b"PK\x03\x04" + b"\x00" * 30

    with pytest.raises(SecDataError, match="SEC_USER_AGENT"):
        download_quarter(2024, 1, tmp_path, "", fetch)
    path = download_quarter(2024, 1, tmp_path, "TradeDesk Test test@example.com", fetch)
    assert path.name == "2024q1_form345.zip" and len(calls) == 2  # fell back to the second URL
    with pytest.raises(SecDataError, match="not a ZIP"):
        download_quarter(2024, 2, tmp_path, "TradeDesk Test test@example.com", lambda u, a: b"<html>")


# ---- strategy -------------------------------------------------------------------------
def price_bars(symbol="ACME", price=51.0, volume=200_000) -> list[Bar]:
    days = CAL.trading_days(date(2023, 9, 1), date(2024, 2, 29))
    return [Bar(symbol=symbol, ts=CAL.session_close(d), open=D(f"{price:.2f}"),
                high=D(f"{price * 1.01:.2f}"), low=D(f"{price * 0.99:.2f}"), close=D(f"{price:.2f}"),
                volume=volume) for d in days]


def view_until(bars: list[Bar], day: date) -> BarView:
    n = sum(1 for b in bars if b.ts.date() <= day)
    return BarView(bars, n)


def test_strategy_fires_once_on_the_session_after_the_filing():
    rows = [purchase("1", date(2024, 1, 8), date(2024, 1, 10), 50_000),
            purchase("2", date(2024, 1, 11), date(2024, 1, 12), 102_000)]
    strat = InsiderCluster({"min_insiders": 2, "reward_risk": 2}, purchases=rows)
    bars = price_bars()
    fired = [d for d in CAL.trading_days(date(2024, 1, 8), date(2024, 1, 31))
             if strat.scan("ACME", view_until(bars, d))]
    assert fired == [date(2024, 1, 16)]  # filed Fri 12 Jan; Mon 15 Jan is a holiday
    sig = strat.scan("ACME", view_until(bars, date(2024, 1, 16)))
    assert sig.plan.reward_risk >= 2 and "2 insiders bought $152,000" in sig.plan.rationale


def test_strategy_guards_price_mismatch_and_liquidity():
    rows = [purchase("1", date(2024, 1, 8), date(2024, 1, 10), 50_000),
            purchase("2", date(2024, 1, 11), date(2024, 1, 12), 102_000)]
    strat = InsiderCluster({"min_insiders": 2, "reward_risk": 2}, purchases=rows)
    day = date(2024, 1, 16)
    assert strat.scan("ACME", view_until(price_bars(price=120), day)) is None  # reused ticker / bad data
    assert strat.scan("ACME", view_until(price_bars(volume=10_000), day)) is None  # $0.5M a day: too thin


def test_clean_symbol():
    from tradedesk.smartmoney.form4 import clean_symbol

    cases = {"(CALX)": "CALX", "(NYSE:FBC)": "FBC", "NASDAQ: lumo": "LUMO", "GEF,GEF.B": "GEF",
             "brk.b": "BRK.B", " aapl ": "AAPL", "--": None, "N/A": None, "NONE": None, "": None,
             "ABCDEFGH": None, "12AB": None, '"XYZ"': "XYZ"}
    assert {raw: clean_symbol(raw) for raw in cases} == cases
