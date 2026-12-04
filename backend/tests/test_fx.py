from decimal import Decimal

import pytest

from tradedesk.data.fx import EcbFxSource, parse_ecb_csv

# Shape of the ECB csvdata response (trimmed to the columns that matter)
CSV = """KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE,OBS_STATUS
EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,2026-12-03,1.0870,A
EXR.D.GBP.EUR.SP00.A,D,GBP,EUR,SP00,A,2026-12-03,0.8350,A
EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,2026-12-02,1.0800,A
"""


def test_parse_keeps_latest_per_currency():
    assert parse_ecb_csv(CSV) == {"USD": Decimal("1.0870"), "GBP": Decimal("0.8350")}


def test_eur_base():
    src = EcbFxSource(fetch=lambda url: CSV)
    assert src.base_per_usd("EUR") == Decimal(1) / Decimal("1.0870")


def test_cross_rate_for_gbp_base():
    urls = []
    src = EcbFxSource(fetch=lambda url: urls.append(url) or CSV)
    assert src.base_per_usd("GBP") == Decimal("0.8350") / Decimal("1.0870")
    assert "D.USD+GBP.EUR.SP00.A" in urls[0]


def test_usd_base_is_one():
    assert EcbFxSource(fetch=lambda url: CSV).base_per_usd("USD") == Decimal(1)


@pytest.mark.parametrize("fetch", [lambda url: "", lambda url: "garbage", lambda url: 1 / 0])
def test_failures_return_none(fetch):
    assert EcbFxSource(fetch=fetch).base_per_usd("EUR") is None
