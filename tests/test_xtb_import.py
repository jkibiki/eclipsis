from datetime import datetime
from decimal import Decimal
from io import BytesIO

from sqlalchemy import select
from openpyxl import Workbook

from models import PortfolioLedgerEvent
from schemas import LedgerTradeCreate, XtbLedgerImportRequest
from services.xtb_import import load_xtb_events, parse_xtb_workbook


HEADERS = (
    "Type", "Instrument", "Ticker", "Category", "Time", "Amount", "ID",
    "Comment", "Product", "Position ID",
)


def xtb_workbook() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Cash Operations"
    sheet.append(["Account number", 123])
    sheet.append(["Cash Operations"])
    sheet.append(["Date from (UTC)", datetime(2026, 1, 1)])
    sheet.append(["Date to (UTC)", datetime(2026, 1, 4)])
    sheet.append(HEADERS)
    sheet.append([
        "Stock purchase", "ETF", "VWCE.DE", "ETF", datetime(2026, 1, 1, 10),
        452.25, 1001, "OPEN BUY 2/2 @ 50", "IKE", 88,
    ])
    sheet.append([
        "Stock sell", "ETF", "VWCE.DE", "ETF", datetime(2026, 1, 2, 10),
        251.735, 1002, "CLOSE BUY 1/2 @ 55", "IKE", 88,
    ])
    sheet.append([
        "SEC fee", "ETF", "VWCE.DE", "ETF", datetime(2026, 1, 2, 10),
        -0.5, 1005, "Fee", "IKE", 88,
    ])
    sheet.append([
        "Dividend", "ETF", "VWCE.DE", "ETF", datetime(2026, 1, 3, 10),
        4.25, 1003, "Dividend", "IKE", 88,
    ])
    sheet.append([
        "Withholding tax", "ETF", "VWCE.DE", "ETF", datetime(2026, 1, 3, 10),
        -0.64, 1004, "Tax", "IKE", 88,
    ])
    sheet.append([
        "Deposit", None, None, None, datetime(2026, 1, 3, 11),
        100, 1006, "Deposit", "IKE", None,
    ])
    sheet.append(["Total"])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def test_xlsx_parser_maps_trades_dividend_tax_and_skips_cash_flows():
    batch = parse_xtb_workbook("IKE_12345678.xlsx", xtb_workbook())

    assert batch.account_type == "IKE"
    assert batch.ignored_operations == 2
    assert [event.event_type for event in batch.events] == ["BUY", "SELL", "DIVIDEND"]
    buy, sell, dividend = batch.events
    assert buy.fx_rate_to_base == Decimal("4.500000000000")
    assert buy.fx_fee_amount == Decimal("2.25000000")
    assert sell.fx_rate_to_base == Decimal("4.600000000000")
    assert sell.commission_amount == Decimal("0.50000000")
    assert sell.fx_fee_amount == Decimal("1.26500000")
    assert dividend.currency == "PLN"
    assert dividend.gross_amount == Decimal("4.89")
    assert dividend.tax_amount == Decimal("0.64")
    assert dividend.gross_amount - dividend.tax_amount == Decimal("4.25")
    assert "source_id=1004" in dividend.notes


def test_xlsx_parser_requires_account_filename_and_valid_trade_description():
    source = xtb_workbook()
    try:
        parse_xtb_workbook("statement.xlsx", source)
    except ValueError as exc:
        assert "IKE_ lub PLN_" in str(exc)
    else:
        raise AssertionError("Unexpected filename accepted")

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Cash Operations"
    for row in (
        ["Cash Operations"],
        ["Date from (UTC)", datetime(2026, 1, 1)],
        ["Date to (UTC)", datetime(2026, 1, 2)],
        HEADERS,
        ["Stock purchase", "ETF", "VWCE.DE", "ETF", datetime(2026, 1, 1), 100, 1, "unexpected", "IKE", 1],
    ):
        sheet.append(row)
    output = BytesIO()
    workbook.save(output)
    try:
        parse_xtb_workbook("PLN_12345678.xlsx", output.getvalue())
    except ValueError as exc:
        assert "opisu transakcji" in str(exc)
    else:
        raise AssertionError("Unexpected trade description accepted")


def test_xlsx_import_preview_commit_is_idempotent_and_skips_manual_trade(db):
    batch = parse_xtb_workbook("IKE_12345678.xlsx", xtb_workbook())
    append_manual = LedgerTradeCreate(
        event_type="BUY",
        symbol="VWCE.DE",
        broker="XTB",
        account_type="IKE",
        quantity=Decimal("2"),
        unit_price=Decimal("50"),
        currency="EUR",
        fx_rate_to_base=Decimal("4.5"),
        occurred_at=datetime(2026, 1, 1, 12),
        notes="Manual Telegram trade",
    )
    from services.portfolio_ledger import append_events

    append_events(db, [append_manual])
    db.commit()

    preview = load_xtb_events(db, batch.events, commit=False)
    assert (preview.new_events, preview.already_imported, preview.matched_manual) == (2, 1, 1)
    assert len(list(db.scalars(select(PortfolioLedgerEvent)))) == 1

    committed = load_xtb_events(db, batch.events, commit=True)
    assert (committed.new_events, committed.already_imported, committed.matched_manual) == (2, 1, 1)
    repeated = load_xtb_events(db, batch.events, commit=True)
    assert (repeated.new_events, repeated.already_imported, repeated.matched_manual) == (0, 3, 1)
    assert len(list(db.scalars(select(PortfolioLedgerEvent)))) == 3


def test_xtb_import_api_preview_does_not_write_and_commit_is_repeatable(client):
    events = parse_xtb_workbook("IKE_12345678.xlsx", xtb_workbook()).events
    payload = XtbLedgerImportRequest(
        events=[event.model_dump(mode="json") for event in events],
    )

    preview = client.post(
        "/portfolio-ledger/xtb-import/preview",
        json=payload.model_dump(mode="json"),
    )
    assert preview.status_code == 200
    assert preview.json()["new_events"] == 3
    assert preview.json()["committed"] is False
    assert client.get("/portfolio-ledger/events").json()["total"] == 0

    committed = client.post(
        "/portfolio-ledger/xtb-import",
        json=payload.model_dump(mode="json"),
    )
    assert committed.status_code == 200
    assert committed.json()["new_events"] == 3
    assert committed.json()["committed"] is True
    repeated = client.post(
        "/portfolio-ledger/xtb-import",
        json=payload.model_dump(mode="json"),
    )
    assert repeated.status_code == 200
    assert repeated.json()["new_events"] == 0
    assert repeated.json()["already_imported"] == 3
    assert client.get("/portfolio-ledger/events").json()["total"] == 3
