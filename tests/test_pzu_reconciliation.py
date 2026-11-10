from datetime import datetime
from decimal import Decimal

from schemas import LedgerTradeCreate
from scripts.reconcile_pzu_ledger import reconcile_pzu
from services.portfolio_ledger import append_events
from models import PortfolioLedgerEvent
from sqlalchemy import select


def pzu_trade(
    event_type: str,
    day: datetime,
    quantity: str,
    price: str,
    fee: str,
    source_id: str,
) -> LedgerTradeCreate:
    return LedgerTradeCreate(
        event_type=event_type,
        symbol="PZU",
        broker="MBANK",
        account_type="STANDARD",
        quantity=Decimal(quantity),
        unit_price=Decimal(price),
        currency="PLN",
        commission_amount=Decimal(fee),
        commission_currency="PLN",
        commission_fx_rate_to_base=Decimal("1"),
        fx_rate_to_base=Decimal("1"),
        occurred_at=day,
        notes=f"eMakler source_id={source_id}",
    )


def test_pzu_split_transfer_fee_and_hispw_purchase_are_idempotent(db):
    source_events = [
        pzu_trade("BUY", datetime(2013, 5, 15), "11", "446.10", "19.14", "2013-1"),
        pzu_trade("SELL", datetime(2013, 8, 20), "11", "462.80", "19.85", "2013-2"),
        pzu_trade("BUY", datetime(2013, 8, 21), "11", "430.85", "18.48", "2013-3"),
        pzu_trade("BUY", datetime(2013, 8, 29), "11", "439.00", "18.83", "2013-4"),
        pzu_trade("SELL", datetime(2013, 9, 4), "11", "412.20", "17.68", "2013-5"),
        pzu_trade("SELL", datetime(2013, 9, 5), "11", "408.45", "17.52", "2013-6"),
        pzu_trade("BUY", datetime(2013, 9, 11), "11", "420.00", "18.02", "2013-7"),
        pzu_trade("SELL", datetime(2013, 9, 24), "11", "440.00", "18.88", "2013-8"),
        pzu_trade("BUY", datetime(2014, 3, 17), "12", "415.00", "19.42", "2014-1"),
        pzu_trade("SELL", datetime(2014, 5, 21), "12", "438.50", "20.52", "2014-2"),
        pzu_trade("BUY", datetime(2014, 9, 8), "12", "499.60", "23.38", "2014-3"),
        pzu_trade("BUY", datetime(2025, 1, 27), "8", "50.50", "5.00", "2025-1"),
        pzu_trade("BUY", datetime(2025, 9, 25), "8", "56.20", "5.00", "2025-2"),
    ]
    append_events(db, source_events)
    db.commit()

    preview = reconcile_pzu(db, commit=False)
    assert preview["pre_split_events_adjusted"] == 11
    assert preview["new_transfer_events"] == 3
    assert preview["mbank_pzu_quantity"] == 0
    assert preview["bossa_pzu_quantity"] == Decimal("144.00000000")
    assert len(list(db.scalars(select(PortfolioLedgerEvent)))) == len(source_events)

    committed = reconcile_pzu(db, commit=True)
    assert committed["pre_split_events_adjusted"] == 11
    assert committed["new_transfer_events"] == 3

    repeated = reconcile_pzu(db, commit=True)
    assert repeated["pre_split_events_adjusted"] == 0
    assert repeated["new_transfer_events"] == 0
    assert repeated["already_reconciled"] is True
    assert repeated["transfer_fee_pln"] == Decimal("50")
    assert repeated["bossa_pzu_cost_basis_pln"] == Decimal("7445.42")

    adjusted = list(db.scalars(
        select(PortfolioLedgerEvent).where(
            PortfolioLedgerEvent.symbol == "PZU",
            PortfolioLedgerEvent.broker == "MBANK",
        ).order_by(PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id)
    ))
    assert adjusted[0].quantity == Decimal("110.00000000")
    assert adjusted[0].unit_price == Decimal("44.6100")