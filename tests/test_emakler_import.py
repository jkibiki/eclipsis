from datetime import datetime
from decimal import Decimal
from sqlalchemy import select

import pytest

from models import PortfolioLedgerEvent
from scripts.import_emakler_transactions import (
    EXPECTED_HEADER,
    build_events,
    load_events,
    preview,
    read_transactions,
)


def write_export(path, rows):
    lines = ["mBank export", "", ";".join(EXPECTED_HEADER), *rows]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("cp1250"))


def test_read_emakler_transactions_preserves_identical_fills_and_actual_fees(tmp_path):
    path = tmp_path / "transactions.csv"
    row = (
        "03.02.2025 14:17:01;SOFTBANK GRP;DEU-XETRA;K;100;59,87;EUR;"
        "73,52;PLN;25 351,95;PLN"
    )
    write_export(path, [row, row])

    transactions = read_transactions([path])
    summary = preview(transactions)

    assert len(transactions) == 2
    assert transactions[0].event_type == "BUY"
    assert transactions[0].occurred_at == datetime(2025, 2, 3, 13, 17, 1)
    assert transactions[0].quantity == Decimal("100")
    assert transactions[0].commission_amount == Decimal("73.52")
    assert transactions[0].commission_currency == "PLN"
    assert transactions[0].fx_rate_to_base == Decimal("25351.95") / Decimal("5987")
    assert transactions[0].source_id != transactions[1].source_id
    assert summary["commission_totals"] == {"PLN": Decimal("147.04")}
    assert summary["unresolved_fx"] == 0


def test_read_emakler_transactions_rejects_incomplete_row(tmp_path):
    path = tmp_path / "bad.csv"
    write_export(path, ["03.02.2025 14:17:01;SOFTBANK GRP"])

    with pytest.raises(ValueError, match="expected 11 columns"):
        read_transactions([path])


def test_build_events_maps_aliases_and_estimates_etf_liquidation(tmp_path):
    path = tmp_path / "transactions.csv"
    write_export(path, [
        "03.02.2025 14:17:01;SOFTBANK GRP;DEU-XETRA;K;100;59,87;EUR;"
        "73,52;PLN;25 351,95;PLN",
        "03.02.2025 14:17:01;ALIOR1;WWA-GPW;K;10;50,00;PLN;"
        "5,00;PLN;505,00;PLN",
    ])

    events = build_events(read_transactions([path]))
    softbank, alior, liquidation = events

    assert softbank.symbol == "SFT0.F"
    assert softbank.fx_rate_to_base == Decimal("4.234499749457")
    assert softbank.commission_fx_rate_to_base == Decimal("1")
    assert alior.symbol == "ALIOR"
    assert liquidation.event_type == "SELL"
    assert liquidation.symbol == "ETFW20L"
    assert liquidation.quantity == Decimal("20")
    assert liquidation.unit_price == Decimal("55.10")
    assert liquidation.fx_rate_to_base == Decimal("4.5752")
    assert "estimated gross 5041.87 PLN" in liquidation.notes


def test_load_events_is_atomic_and_idempotent(db, tmp_path):
    path = tmp_path / "complete-history.csv"
    write_export(path, [
        "03.02.2013 14:17:01;PKOBP;WWA-GPW;K;10;50,00;PLN;"
        "5,00;PLN;505,00;PLN",
        "03.03.2013 14:17:01;PKOBP;WWA-GPW;S;5;55,00;PLN;"
        "5,00;PLN;270,00;PLN",
        "03.02.2013 14:17:01;ETFW20L;WWA-GPW;K;60;50,00;PLN;"
        "5,00;PLN;3005,00;PLN",
        "03.03.2013 14:17:01;ETFW20L;WWA-GPW;S;40;55,00;PLN;"
        "5,00;PLN;2195,00;PLN",
    ])
    transactions = read_transactions([path])
    events = build_events(transactions)

    imported, skipped = load_events(db, events, commit=False)
    assert imported == len(events)
    assert skipped == 0
    assert db.scalar(select(PortfolioLedgerEvent.id)) is None

    imported, skipped = load_events(db, events, commit=True)
    assert imported == len(events)
    assert skipped == 0

    imported, skipped = load_events(db, events, commit=True)
    assert imported == 0
    assert skipped == len(events)
    assert len(list(db.scalars(select(PortfolioLedgerEvent)))) == len(events)
