"""CUSIP -> ticker via OpenFIGI (free, run by Bloomberg): https://www.openfigi.com/api

Without a key: 25 requests a minute, 10 CUSIPs a request. With a free key
(OPENFIGI_API_KEY): 25 requests every 6 seconds, 100 CUSIPs a request.
Results, including "not found", are cached in a JSON file so each CUSIP is
looked up once.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .form4 import SecDataError, clean_symbol

URL = "https://api.openfigi.com/v3/mapping"
STOCK_TYPES = {"Common Stock", "Depositary Receipt", "ADR", "REIT", "Ordinary Shares"}

Post = Callable[[str, bytes, dict[str, str]], str]


def _http_post(url: str, body: bytes, headers: dict[str, str]) -> str:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise SecDataError("OpenFIGI rate limit") from None
        raise SecDataError(f"OpenFIGI HTTP {exc.code}") from None


def pick_ticker(result: dict) -> str | None:
    for item in result.get("data") or []:
        if item.get("exchCode") != "US":
            continue
        kind = {item.get("securityType"), item.get("securityType2")}
        if kind & STOCK_TYPES and item.get("ticker"):
            return clean_symbol(str(item["ticker"]).replace("/", "."))
    return None


def map_cusips(
    cusips: list[str],
    cache_path: Path,
    api_key: str = "",
    post: Post = _http_post,
    sleep: Callable[[float], None] = time.sleep,
    progress: Callable[[str], None] | None = None,
) -> dict[str, str | None]:
    cache: dict[str, str | None] = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    todo = sorted({c for c in cusips if c not in cache})
    batch, pause = (100, 0.25) if api_key else (10, 2.5)
    headers = {"Content-Type": "application/json", **({"X-OPENFIGI-APIKEY": api_key} if api_key else {})}
    for i in range(0, len(todo), batch):
        chunk = todo[i : i + batch]
        body = json.dumps([{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in chunk]).encode()
        for attempt in range(5):
            try:
                results = json.loads(post(URL, body, headers))
                break
            except SecDataError as exc:
                if "rate limit" not in str(exc) or attempt == 4:
                    raise
                sleep(60)
        for cusip, result in zip(chunk, results, strict=True):
            cache[cusip] = pick_ticker(result)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, indent=0, sort_keys=True))
        if progress and (i // batch) % 20 == 0:
            progress(f"  OpenFIGI: {min(i + batch, len(todo))} of {len(todo)} CUSIPs")
        sleep(pause)
    return {c: cache.get(c) for c in cusips}
