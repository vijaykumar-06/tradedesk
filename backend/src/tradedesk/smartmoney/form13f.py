"""Fund holdings from the SEC's Form 13F data sets.

Managers with over $100M in US equities file their holdings each quarter, up
to 45 days after quarter end: https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets
Each data set is a ZIP of tab-separated tables (UTF-8, dates DD-MON-YYYY),
50-100 MB each. VALUE is in thousands of dollars for filings before
2023-01-03 and in dollars from then on.

We keep, per original 13F-HR holdings report: common-stock positions (shares,
no options), summed per CUSIP. To keep the file small, only managers with at
most MAX_POSITIONS positions are stored, plus the FAMOUS managers whatever
their size. Amendments are skipped (most add late positions; a few restate).
"""

from __future__ import annotations

import csv
import io
import re
import time
import urllib.error
import urllib.request
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .form4 import SecDataError

csv.field_size_limit(10_000_000)

INDEX_URL = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
SEC_ROOT = "https://www.sec.gov"
MAX_POSITIONS = 40
VALUE_IN_DOLLARS_FROM = date(2023, 1, 3)

# Well-known investors, matched against the filer name (upper case). Following
# this list has hindsight bias: we know these names because they did well.
FAMOUS = (
    "BERKSHIRE HATHAWAY INC",
    "SCION ASSET MANAGEMENT",
    "PERSHING SQUARE CAPITAL",
    "BAUPOST GROUP",
    "APPALOOSA",
    "GREENLIGHT CAPITAL",
    "THIRD POINT",
    "HIMALAYA CAPITAL",
    "DUQUESNE FAMILY OFFICE",
    "AKRE CAPITAL",
    "FAIRHOLME CAPITAL",
    "VALUEACT",
    "ICAHN",
    "LONE PINE CAPITAL",
    "TIGER GLOBAL",
    "VIKING GLOBAL",
    "COATUE",
    "GOTHAM ASSET",
    "SOROS FUND",
    "TWEEDY, BROWNE",
    "RUANE, CUNNIFF",
    "GLENVIEW CAPITAL",
    "TRIAN FUND",
    "ELLIOTT INVESTMENT",
    "ELLIOTT MANAGEMENT",
    "MARKEL",
)


def is_famous(manager: str) -> bool:
    name = manager.upper()
    return any(f in name for f in FAMOUS)


@dataclass(frozen=True)
class Holding:
    cik: str
    manager: str
    accession: str
    filing_date: date  # when the market could know
    period: date  # quarter end the holdings are for
    cusip: str
    issuer: str
    shares: int
    value: int  # USD
    weight: float  # share of this filing's common-stock value
    positions: int  # common-stock positions in this filing


def _date(text: str) -> date | None:
    try:
        return datetime.strptime((text or "").strip(), "%d-%b-%Y").date()
    except ValueError:
        return None


def _int(text: str) -> int | None:
    try:
        return int(Decimal((text or "").strip().replace(",", "")))
    except (InvalidOperation, ValueError):
        return None


def _table(zf: zipfile.ZipFile, name: str) -> Iterable[dict[str, str]]:
    member = next((m for m in zf.namelist() if Path(m).stem.upper() == name), None)
    if member is None:
        raise SecDataError(f"{name} table missing from {zf.filename}")
    with zf.open(member) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
        yield from csv.DictReader(text, delimiter="\t", quoting=csv.QUOTE_NONE)


def parse_dataset(path: Path) -> list[Holding]:
    with zipfile.ZipFile(path) as zf:
        subs: dict[str, tuple[date, date, str]] = {}
        for r in _table(zf, "SUBMISSION"):
            if r.get("SUBMISSIONTYPE", "").strip() != "13F-HR":
                continue
            filed, period = _date(r.get("FILING_DATE", "")), _date(r.get("PERIODOFREPORT", ""))
            if filed and period:
                subs[r["ACCESSION_NUMBER"]] = (filed, period, r.get("CIK", "").strip())
        names: dict[str, str] = {}
        for r in _table(zf, "COVERPAGE"):
            acc = r["ACCESSION_NUMBER"]
            if acc in subs and r.get("ISAMENDMENT", "").strip().upper() not in {"Y", "TRUE", "1"}:
                names[acc] = (r.get("FILINGMANAGER_NAME") or "").strip()

        positions: dict[str, dict[str, list]] = defaultdict(dict)
        for r in _table(zf, "INFOTABLE"):
            acc = r["ACCESSION_NUMBER"]
            if acc not in names or (r.get("PUTCALL") or "").strip():
                continue
            if (r.get("SSHPRNAMTTYPE") or "").strip().upper() != "SH":
                continue
            cusip = (r.get("CUSIP") or "").strip().upper()
            shares, value = _int(r.get("SSHPRNAMT", "")), _int(r.get("VALUE", ""))
            if len(cusip) != 9 or not shares or shares <= 0 or value is None or value < 0:
                continue
            if subs[acc][0] < VALUE_IN_DOLLARS_FROM:
                value *= 1000
            row = positions[acc].setdefault(cusip, [(r.get("NAMEOFISSUER") or "").strip(), 0, 0])
            row[1] += shares
            row[2] += value

    out: list[Holding] = []
    for acc, rows in positions.items():
        name = names[acc]
        if len(rows) > MAX_POSITIONS and not is_famous(name):
            continue
        total = sum(v for _, _, v in rows.values())
        if total <= 0:
            continue
        filed, period, cik = subs[acc]
        for cusip, (issuer, shares, value) in rows.items():
            out.append(
                Holding(cik, name, acc, filed, period, cusip, issuer, shares, value, value / total, len(rows))
            )
    return out


def _http_get(url: str, user_agent: str, timeout: float = 300) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def dataset_urls(index_html: str) -> list[str]:
    """Links to *_form13f.zip on the SEC's data-set page, oldest first."""
    links = sorted(set(re.findall(r'href="([^"]+_form13f\.zip)"', index_html)))
    return [SEC_ROOT + link if link.startswith("/") else link for link in links]


def dataset_year(url: str) -> int | None:
    m = re.search(r"(\d{4})q\d_form13f\.zip$", url) or re.search(r"\d{2}[a-z]{3}(\d{4})-", url)
    return int(m.group(1)) if m else None


def download(url: str, folder: Path, user_agent: str, fetch: Callable[[str, str], bytes] = _http_get) -> Path:
    if not user_agent or "@" not in user_agent:
        raise SecDataError('Set SEC_USER_AGENT in backend/.env, e.g. "TradeDesk Your Name you@example.com"')
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / url.rsplit("/", 1)[1]
    if path.exists() and zipfile.is_zipfile(path):
        return path
    try:
        data = fetch(url, user_agent)
    except urllib.error.HTTPError as exc:
        raise SecDataError(f"{path.name}: HTTP {exc.code}") from None
    if not data.startswith(b"PK"):
        raise SecDataError(f"{path.name}: not a ZIP (the SEC may be refusing the request)")
    tmp = path.with_suffix(".zip.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    time.sleep(1)
    return path


SCHEMA = pa.schema(
    [
        ("cik", pa.string()),
        ("manager", pa.string()),
        ("accession", pa.string()),
        ("filing_date", pa.date32()),
        ("period", pa.date32()),
        ("cusip", pa.string()),
        ("issuer", pa.string()),
        ("shares", pa.int64()),
        ("value", pa.int64()),
        ("weight", pa.float64()),
        ("positions", pa.int32()),
    ]
)


def save_holdings(holdings: list[Holding], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(pa.Table.from_pylist([asdict(h) for h in holdings], schema=SCHEMA), tmp)
    tmp.replace(path)


def load_holdings(path: Path) -> list[Holding]:
    if not path.exists():
        return []
    return [Holding(**r) for r in pq.read_table(path, schema=SCHEMA).to_pylist()]
