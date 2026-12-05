"""SEC insider transactions (Forms 3/4/5) from the SEC's quarterly data sets.

https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets
Each quarter is a ZIP of tab-separated tables (UTF-8, dates DD-MON-YYYY). We keep
only open-market purchases (transaction code P, acquired) on Form 4 by an
officer or director, and save them to `data/sec/purchases.parquet`.

The SEC asks automated clients to identify themselves: set SEC_USER_AGENT to
"TradeDesk Your Name your@email" and keep under 10 requests a second.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

log = logging.getLogger(__name__)
csv.field_size_limit(10_000_000)  # some remarks fields are long

URLS = (
    "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{y}q{q}_form345.zip",
    "https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/{y}q{q}_form345.zip",
)
FORM4 = {"4", "4/A"}


class SecDataError(RuntimeError):
    pass


@dataclass(frozen=True)
class InsiderPurchase:
    symbol: str
    issuer_cik: str
    owner_cik: str
    owner_name: str
    role: str            # "director", "officer" or "director+officer"
    title: str
    trans_date: date
    filing_date: date    # the day the market could know
    shares: Decimal
    price: Decimal
    value: Decimal
    accession: str


def _date(text: str) -> date | None:
    text = (text or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _dec(text: str) -> Decimal | None:
    try:
        value = Decimal((text or "").strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


_TICKER = re.compile(r"^[A-Z][A-Z0-9]{0,5}(\.[A-Z])?$")


def clean_symbol(raw: str) -> str | None:
    """Tidy a ticker as typed in a filing: "(CALX)" -> CALX, "NYSE:FBC" -> FBC,
    "GEF,GEF.B" -> GEF, "brk.b" -> BRK.B. Returns None for anything else ("--", "N/A")."""
    text = (raw or "").upper().strip().strip("\"'()[] ")
    if text in {"NONE", "NA", "N/A", "N.A.", "-", "--"}:
        return None
    if ":" in text:  # exchange prefix, e.g. "NYSE:FBC" or "NASDAQ: LUMO"
        text = text.rsplit(":", 1)[1].strip()
    text = re.split(r"[,;/\s]+", text)[0] if text else ""
    text = text.strip("()[] .")
    return text if _TICKER.match(text) else None


def _role(relationship: str) -> str:
    rel = relationship.upper()
    roles = [r for r, key in (("director", "DIRECTOR"), ("officer", "OFFICER")) if key in rel]
    return "+".join(roles)


def _table(zf: zipfile.ZipFile, name: str) -> Iterable[dict[str, str]]:
    member = next((m for m in zf.namelist() if Path(m).stem.upper() == name), None)
    if member is None:
        raise SecDataError(f"{name} table missing from {zf.filename}")
    with zf.open(member) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
        yield from csv.DictReader(text, delimiter="\t", quoting=csv.QUOTE_NONE)


def parse_quarter(path: Path) -> list[InsiderPurchase]:
    """Open-market Form 4 purchases by officers or directors in one quarterly ZIP."""
    with zipfile.ZipFile(path) as zf:
        subs = {}
        for r in _table(zf, "SUBMISSION"):
            if r.get("DOCUMENT_TYPE", "").strip() in FORM4:
                filed = _date(r.get("FILING_DATE", ""))
                symbol = clean_symbol(r.get("ISSUERTRADINGSYMBOL", ""))
                if filed and symbol:
                    subs[r["ACCESSION_NUMBER"]] = (symbol, r.get("ISSUERCIK", "").strip(), filed)
        owners: dict[str, list[tuple[str, str, str, str]]] = {}
        for r in _table(zf, "REPORTINGOWNER"):
            acc = r["ACCESSION_NUMBER"]
            role = _role(r.get("RPTOWNER_RELATIONSHIP", ""))
            if acc in subs and role:
                owners.setdefault(acc, []).append((r.get("RPTOWNERCIK", "").strip(),
                                                   r.get("RPTOWNERNAME", "").strip(), role,
                                                   (r.get("RPTOWNER_TITLE") or "").strip()))
        out = []
        for r in _table(zf, "NONDERIV_TRANS"):
            acc = r["ACCESSION_NUMBER"]
            if (acc not in owners or r.get("TRANS_CODE", "").strip() != "P"
                    or r.get("TRANS_ACQUIRED_DISP_CD", "").strip() != "A"):
                continue
            shares, price = _dec(r.get("TRANS_SHARES", "")), _dec(r.get("TRANS_PRICEPERSHARE", ""))
            traded = _date(r.get("TRANS_DATE", ""))
            if not shares or not price or shares <= 0 or price <= 0 or traded is None:
                continue
            symbol, cik, filed = subs[acc]
            # joint filings list several owners for the same shares: credit the first only
            owner_cik, name, role, title = owners[acc][0]
            out.append(InsiderPurchase(symbol, cik, owner_cik, name, role, title, traded, filed,
                                       shares, price, (shares * price).quantize(Decimal("0.01")), acc))
    return out


def _http_get(url: str, user_agent: str, timeout: float = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def download_quarter(year: int, quarter: int, folder: Path, user_agent: str,
                     fetch: Callable[[str, str], bytes] = _http_get) -> Path:
    """Download one quarterly ZIP unless it is already there."""
    if not user_agent or "@" not in user_agent:
        raise SecDataError('Set SEC_USER_AGENT in backend/.env, e.g. "TradeDesk Your Name you@example.com"')
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{year}q{quarter}_form345.zip"
    if path.exists() and zipfile.is_zipfile(path):
        return path
    last_error: Exception | None = None
    for template in URLS:
        try:
            data = fetch(template.format(y=year, q=quarter), user_agent)
        except urllib.error.HTTPError as exc:
            last_error = exc
            continue
        if not data.startswith(b"PK"):
            last_error = SecDataError("not a ZIP (the SEC may be refusing the request)")
            continue
        tmp = path.with_suffix(".zip.tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        time.sleep(0.5)  # be polite
        return path
    raise SecDataError(f"{year}q{quarter}: download failed ({last_error})")


SCHEMA = pa.schema([
    ("symbol", pa.string()), ("issuer_cik", pa.string()), ("owner_cik", pa.string()),
    ("owner_name", pa.string()), ("role", pa.string()), ("title", pa.string()),
    ("trans_date", pa.date32()), ("filing_date", pa.date32()),
    ("shares", pa.decimal128(18, 2)), ("price", pa.decimal128(18, 4)),
    ("value", pa.decimal128(20, 2)), ("accession", pa.string()),
])


def save_purchases(purchases: list[InsiderPurchase], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [asdict(p) | {"price": p.price.quantize(Decimal("0.0001"))} for p in purchases]
    table = pa.Table.from_pylist(rows, schema=SCHEMA)
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp)
    tmp.replace(path)


def load_purchases(path: Path) -> list[InsiderPurchase]:
    if not path.exists():
        return []
    return [InsiderPurchase(**r) for r in pq.read_table(path, schema=SCHEMA).to_pylist()]
