"""Exchange rates from the European Central Bank's free daily reference rates.

Used when IBKR cannot supply a rate (it only reports rates for currencies the
account holds, and its FX market data needs a separate permission). ECB rates
are published once per business day (~16:00 CET) and are quoted per 1 EUR.
"""

from __future__ import annotations

import csv
import io
import logging
import urllib.request
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

log = logging.getLogger(__name__)

ECB_URL = ("https://data-api.ecb.europa.eu/service/data/EXR/D.{codes}.EUR.SP00.A"
           "?lastNObservations=1&format=csvdata")


def _http_get(url: str, timeout: float = 5) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "TradeDesk/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def parse_ecb_csv(text: str) -> dict[str, Decimal]:
    """Latest rate per currency, in units of that currency per 1 EUR."""
    latest: dict[str, tuple[str, Decimal]] = {}
    for row in csv.DictReader(io.StringIO(text)):
        try:
            currency, period, value = row["CURRENCY"], row["TIME_PERIOD"], Decimal(row["OBS_VALUE"])
        except (KeyError, InvalidOperation, TypeError):
            continue
        if value > 0 and (currency not in latest or period > latest[currency][0]):
            latest[currency] = (period, value)
    return {c: v for c, (_, v) in latest.items()}


class EcbFxSource:
    def __init__(self, fetch: Callable[[str], str] = _http_get) -> None:
        self._fetch = fetch

    def base_per_usd(self, base: str) -> Decimal | None:
        """Units of `base` currency per 1 USD, or None if unavailable."""
        base = base.upper()
        codes = "USD" if base in ("EUR", "USD") else f"USD+{base}"
        try:
            rates = parse_ecb_csv(self._fetch(ECB_URL.format(codes=codes)))
        except Exception as exc:  # network or format problem: caller falls back
            log.warning("ECB exchange rate unavailable: %s", exc)
            return None
        usd_per_eur = rates.get("USD")
        if not usd_per_eur:
            return None
        if base == "USD":
            return Decimal(1)
        base_per_eur = Decimal(1) if base == "EUR" else rates.get(base)
        return (base_per_eur / usd_per_eur) if base_per_eur else None
