"""Form 13F parsing, best-idea events, consensus, OpenFIGI mapping and fund strategies."""

from __future__ import annotations

import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from tradedesk.data.calendar import UsEquityCalendar
from tradedesk.domain.models import Bar
from tradedesk.smartmoney.figi import map_cusips, pick_ticker
from tradedesk.smartmoney.form4 import SecDataError
from tradedesk.smartmoney.form13f import (
    Holding,
    dataset_urls,
    dataset_year,
    load_holdings,
    parse_dataset,
    save_holdings,
)
from tradedesk.smartmoney.funds import best_idea_events, consensus
from tradedesk.strategy.base import BarView
from tradedesk.strategy.funds import FundBestIdeas

CAL = UsEquityCalendar()
D = Decimal
AAA, BBB, CCC = "000000AA1", "000000BB2", "000000CC3"


def write_13f(path: Path) -> Path:
    big_rows = [f"A3\t{100 + i}\tFILLER {i}\tCOM\t{i:09d}\t\t1\t10\tSH\t\tSOLE" for i in range(45)]
    tables = {
        "SUBMISSION.tsv": [
            "ACCESSION_NUMBER\tFILING_DATE\tSUBMISSIONTYPE\tCIK\tPERIODOFREPORT",
            "A0\t14-FEB-2022\t13F-HR\t1\t31-DEC-2021",
            "A1\t13-MAY-2022\t13F-HR\t1\t31-MAR-2022",
            "A2\t20-MAY-2022\t13F-HR/A\t1\t31-MAR-2022",
            "A3\t13-MAY-2022\t13F-HR\t3\t31-MAR-2022",
            "A4\t14-FEB-2023\t13F-HR\t4\t31-DEC-2022",
            "A5\t14-MAY-2023\t13F-HR\t4\t31-MAR-2023",
        ],
        "COVERPAGE.tsv": [
            "ACCESSION_NUMBER\tISAMENDMENT\tFILINGMANAGER_NAME\tREPORTTYPE",
            "A0\tN\tSmall Value LP\t13F HOLDINGS REPORT",
            "A1\tN\tSmall Value LP\t13F HOLDINGS REPORT",
            "A2\tY\tSmall Value LP\t13F HOLDINGS REPORT",
            "A3\tN\tHuge Index Fund\t13F HOLDINGS REPORT",
            "A4\tN\tOther Partners\t13F HOLDINGS REPORT",
            "A5\tN\tOther Partners\t13F HOLDINGS REPORT",
        ],
        "INFOTABLE.tsv": [
            "ACCESSION_NUMBER\tINFOTABLE_SK\tNAMEOFISSUER\tTITLEOFCLASS\tCUSIP\tFIGI\tVALUE\tSSHPRNAMT\tSSHPRNAMTTYPE\tPUTCALL\tINVESTMENTDISCRETION",
            f"A0\t1\tAAA CORP\tCOM\t{AAA}\t\t500\t10000\tSH\t\tSOLE",
            f"A0\t2\tCCC INC\tCOM\t{CCC}\t\t500\t5000\tSH\t\tSOLE",
            f"A1\t3\tAAA CORP\tCOM\t{AAA}\t\t600\t10000\tSH\t\tSOLE",
            f"A1\t4\tAAA CORP\tCOM\t{AAA}\t\t600\t10000\tSH\t\tDFND",  # split rows, summed
            f"A1\t5\tBBB CO\tCOM\t{BBB}\t\t300\t3000\tSH\t\tSOLE",  # new
            f"A1\t6\tBBB CO\tCOM\t{BBB}\t\t900\t3000\tSH\tCall\tSOLE",  # option: skipped
            f"A1\t7\tBOND\tNOTE\t{CCC}\t\t100\t100000\tPRN\t\tSOLE",  # bond: skipped
            f"A2\t8\tLATE\tCOM\t{CCC}\t\t999\t1\tSH\t\tSOLE",  # amendment: skipped
            *big_rows,
            f"A4\t9\tAAA CORP\tCOM\t{AAA}\t\t1000000\t10000\tSH\t\tSOLE",  # 2023: dollars
            f"A5\t10\tAAA CORP\tCOM\t{AAA}\t\t2000000\t20000\tSH\t\tSOLE",
        ],
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, lines in tables.items():
            zf.writestr(name, "\n".join(lines) + "\n")
    return path


def test_parse_13f(tmp_path):
    rows = parse_dataset(write_13f(tmp_path / "x_form13f.zip"))
    by = {(h.accession, h.cusip): h for h in rows}
    assert set(by) == {("A0", AAA), ("A0", CCC), ("A1", AAA), ("A1", BBB), ("A4", AAA), ("A5", AAA)}
    a1 = by[("A1", AAA)]
    assert (a1.shares, a1.value, a1.positions) == (20000, 1_200_000, 2)  # thousands -> dollars, rows summed
    assert a1.weight == pytest.approx(1_200_000 / 1_500_000)
    assert by[("A4", AAA)].value == 1_000_000  # already dollars in 2023
    save_holdings(rows, tmp_path / "h.parquet")
    assert load_holdings(tmp_path / "h.parquet") == rows


def test_dataset_links():
    html = (
        '<a href="/files/structureddata/data/form-13f-data-sets/2020q1_form13f.zip">x</a>'
        '<a href="/files/structureddata/data/form-13f-data-sets/01dec2024-28feb2025_form13f.zip">y</a>'
    )
    urls = dataset_urls(html)
    assert urls[0].startswith("https://www.sec.gov/files/") and len(urls) == 2
    assert [dataset_year(u) for u in urls] == [2024, 2020]
    assert dataset_year("https://x/2020q1_form13f.zip") == 2020
    assert dataset_year("https://x/01dec2024-28feb2025_form13f.zip") == 2024


def test_best_ideas_and_consensus(tmp_path):
    rows = parse_dataset(write_13f(tmp_path / "x_form13f.zip"))
    # positions filter off for this tiny portfolio (1-2 positions)
    events = best_idea_events(rows, min_weight=0.05, min_positions=1)
    got = {(e.manager, e.cusip, e.known_on) for e in events}
    assert ("Small Value LP", AAA, date(2022, 5, 13)) in got  # +100% shares, 80% weight
    assert ("Small Value LP", BBB, date(2022, 5, 13)) in got  # new position, 20% weight
    assert ("Other Partners", AAA, date(2023, 5, 14)) in got  # doubled
    assert not any(e.manager == "Huge Index Fund" for e in events)  # 45 positions: not stored
    assert best_idea_events(rows, min_weight=0.5, min_positions=1).__len__() == 2  # BBB too small
    assert best_idea_events(rows, famous=True) == []

    c1 = consensus(events, min_managers=1)
    assert {(c.cusip, c.known_on) for c in c1} >= {(AAA, date(2022, 5, 13)), (BBB, date(2022, 5, 13))}
    assert consensus(events, min_managers=2) == []  # the two AAA bets are a year apart


def holding(cik, acc, filed, period, cusip, shares, weight, positions=10, manager="M"):
    return Holding(cik, manager, acc, filed, period, cusip, "X", shares, shares * 50, weight, positions)


def test_quarter_gap_and_famous_list():
    rows = [
        holding("9", "a", date(2020, 2, 14), date(2019, 12, 31), AAA, 100, 0.2),
        holding("9", "b", date(2021, 2, 14), date(2020, 12, 31), AAA, 500, 0.2),
    ]  # a year later
    assert best_idea_events(rows) == []
    famous = [
        holding(
            "7", "a", date(2020, 2, 14), date(2019, 12, 31), AAA, 100, 0.1, 300, "BERKSHIRE HATHAWAY INC"
        ),
        holding("7", "b", date(2020, 5, 14), date(2020, 3, 31), AAA, 200, 0.1, 300, "BERKSHIRE HATHAWAY INC"),
    ]
    assert best_idea_events(famous) == []  # 300 positions: not concentrated
    assert len(best_idea_events(famous, famous=True)) == 1


def test_consensus_needs_two_managers_in_window():
    q4, q1 = date(2021, 12, 31), date(2022, 3, 31)
    rows = [
        holding("1", "a0", date(2022, 2, 1), q4, AAA, 100, 0.1, manager="One"),
        holding("1", "a1", date(2022, 5, 2), q1, AAA, 200, 0.1, manager="One"),
        holding("2", "b0", date(2022, 2, 3), q4, BBB, 100, 0.1, manager="Two"),
        holding("2", "b1", date(2022, 5, 12), q1, AAA, 300, 0.1, manager="Two"),
    ]
    (c,) = consensus(best_idea_events(rows), min_managers=2)
    assert (c.cusip, c.known_on, c.managers) == (AAA, date(2022, 5, 12), ("One", "Two"))


def test_figi_mapping(tmp_path):
    assert (
        pick_ticker({"data": [{"exchCode": "US", "securityType": "Common Stock", "ticker": "BRK/B"}]})
        == "BRK.B"
    )
    assert pick_ticker({"data": [{"exchCode": "LN", "securityType": "Common Stock", "ticker": "X"}]}) is None
    assert pick_ticker({"warning": "No identifier found."}) is None
    calls, slept = [], []

    def post(url, body, headers):
        jobs = json.loads(body)
        calls.append(len(jobs))
        if len(calls) == 1:
            raise SecDataError("OpenFIGI rate limit")
        return json.dumps(
            [
                {
                    "data": [
                        {"exchCode": "US", "securityType": "Common Stock", "ticker": "T" + j["idValue"][-1]}
                    ]
                }
                for j in jobs
            ]
        )

    out = map_cusips([AAA, BBB], tmp_path / "c.json", post=post, sleep=slept.append)
    assert out == {AAA: "T1", BBB: "T2"} and 60 in slept
    calls.clear()
    assert map_cusips([AAA], tmp_path / "c.json", post=post, sleep=slept.append) == {AAA: "T1"}
    assert calls == []  # cached


def price_bars(price=50.0) -> list[Bar]:
    days = CAL.trading_days(date(2022, 1, 3), date(2022, 6, 30))
    return [
        Bar(
            symbol="AAA",
            ts=CAL.session_close(d),
            open=D(f"{price:.2f}"),
            high=D(f"{price * 1.01:.2f}"),
            low=D(f"{price * 0.99:.2f}"),
            close=D(f"{price:.2f}"),
            volume=200_000,
        )
        for d in days
    ]


def test_fund_strategy_timing_and_guards():
    q4, q1 = date(2021, 12, 31), date(2022, 3, 31)
    rows = [
        holding("1", "a0", date(2022, 2, 1), q4, AAA, 100, 0.1),
        holding("1", "a1", date(2022, 5, 13), q1, AAA, 200, 0.1),
    ]
    events = {"AAA": consensus(best_idea_events(rows))}
    strat = FundBestIdeas({"min_weight": 0.05, "min_managers": 1}, events=events)
    bars = price_bars()

    def view(day):
        return BarView(bars, sum(1 for b in bars if b.ts.date() <= day))

    fired = [d for d in CAL.trading_days(date(2022, 5, 10), date(2022, 5, 31)) if strat.scan("AAA", view(d))]
    assert fired == [date(2022, 5, 16)]  # filed Fri 13 May -> Mon 16 May
    sig = strat.scan("AAA", view(date(2022, 5, 16)))
    assert sig.plan.reward_risk >= 4 and "13F best idea" in sig.plan.rationale
    far = price_bars(price=120.0)  # implied price is $50: wrong ticker match
    assert strat.scan("AAA", BarView(far, sum(1 for b in far if b.ts.date() <= date(2022, 5, 16)))) is None
