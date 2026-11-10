from datetime import date, datetime
from decimal import Decimal

import pandas as pd

from scripts.backfill_emakler_prices import (
    filter_transactions,
    history_rows,
    instrument_ranges,
    yahoo_ticker,
)
from scripts.import_emakler_transactions import read_transactions
from tests.test_emakler_import import write_export


def test_yahoo_ticker_maps_legacy_warsaw_and_euro_listings():
    assert yahoo_ticker("11BIT") == "11B.WA"
    assert yahoo_ticker("ALIOR") == "ALR.WA"
    assert yahoo_ticker("MODIVO") == "MDV.WA"
    assert yahoo_ticker("PKPCARGO") == "PKP.WA"
    assert yahoo_ticker("SFT0.F") == "SFT0.F"


def test_history_rows_store_daily_unadjusted_closes():
    history = pd.DataFrame(
        {"Close": [Decimal("12.34"), float("nan"), Decimal("0")]},
        index=pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-04"]),
    )

    rows = history_rows("PKOBP", history, "PLN", instrument_id=7)

    assert len(rows) == 1
    assert rows[0].symbol == "PKOBP"
    assert rows[0].price == Decimal("12.34")
    assert rows[0].currency == "PLN"
    assert rows[0].timestamp == datetime(2025, 1, 2)
    assert rows[0].trading_date == date(2025, 1, 2)
    assert rows[0].source == "yfinance"
    assert rows[0].instrument_id == 7
    assert rows[0].adjusted is False


def test_instrument_ranges_use_canonical_aliases_and_first_trade_date(tmp_path):
    path = tmp_path / "transactions.csv"
    write_export(path, [
        "03.02.2025 14:17:01;ALIOR1;WWA-GPW;K;10;50,00;PLN;"
        "5,00;PLN;505,00;PLN",
        "03.03.2025 14:17:01;ALIOR;WWA-GPW;S;5;55,00;PLN;"
        "5,00;PLN;270,00;PLN",
    ])

    ranges = instrument_ranges(read_transactions([path]))

    assert ranges == {"ALIOR": (date(2025, 2, 3), "PLN")}


def test_filter_transactions_accepts_source_or_canonical_symbol(tmp_path):
    path = tmp_path / "transactions.csv"
    write_export(path, [
        "03.02.2025 14:17:01;MODIVO;WWA-GPW;K;20;133,50;PLN;"
        "10,41;PLN;2 680,41;PLN",
    ])

    transactions = read_transactions([path])

    assert filter_transactions(transactions, ["MODIVO"]) == transactions
    assert filter_transactions(transactions, ["CCC"]) == transactions