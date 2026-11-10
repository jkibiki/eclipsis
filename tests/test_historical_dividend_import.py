from datetime import datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select

from models import PortfolioLedgerEvent
from schemas import LedgerTradeCreate
from scripts.import_historical_dividends import (
    DIVIDENDS,
    SOURCE_PREFIX,
    build_dividend_events,
    load_dividends,
)
from services.portfolio_ledger import append_events
from scripts.import_historical_dividends import ZERO


def test_historical_dividend_schedule_has_unique_sources_and_verified_examples():
    events = build_dividend_events()
    source_ids = [
        event.notes[len(SOURCE_PREFIX):].split(";", 1)[0]
        for event in events
    ]
    by_id = dict(zip(source_ids, events))

    assert len(events) == 42
    assert len(source_ids) == len(set(source_ids))
    assert by_id["pzu-2013-installment-2014-10-08"].gross_amount == Decimal("204.00")
    assert by_id["pkobp-2025-payout-2026-08-13"].gross_amount == Decimal("798.20")
    assert by_id["etfsp500-2024-12-13"].gross_amount == Decimal("381.48")
    assert all(event.broker == "MBANK" for event in events)
    assert all(event.account_type == "STANDARD" for event in events)
    assert not any("pkobp-2016" in source_id for source_id in source_ids)


def test_historical_dividend_import_is_atomic_and_idempotent(db):
    events = build_dividend_events()
    quantities_by_symbol = {}
    for event, estimate in zip(events, DIVIDENDS):
        quantities_by_symbol.setdefault(event.symbol, {})[estimate.record_date] = (
            estimate.eligible_shares
        )
    holdings = []
    for symbol, record_dates in quantities_by_symbol.items():
        previous_quantity = ZERO
        for record_date, target_quantity in sorted(record_dates.items()):
            delta = target_quantity - previous_quantity
            if delta:
                holdings.append(LedgerTradeCreate(
                    event_type="BUY" if delta > ZERO else "SELL",
                    symbol=symbol,
                    broker="MBANK",
                    account_type="STANDARD",
                    quantity=abs(delta),
                    unit_price=Decimal("1"),
                    currency="PLN",
                    fx_rate_to_base=Decimal("1"),
                    occurred_at=datetime.combine(
                        record_date - timedelta(days=1), time(12),
                    ),
                    notes="test holding snapshot",
                ))
                previous_quantity = target_quantity
    append_events(db, holdings)
    db.commit()

    imported, skipped = load_dividends(db, events, commit=False)
    assert imported == len(events)
    assert skipped == 0
    assert db.scalar(select(PortfolioLedgerEvent.notes).where(
        PortfolioLedgerEvent.notes.like(f"{SOURCE_PREFIX}%")
    )) is None

    imported, skipped = load_dividends(db, events, commit=True)
    assert imported == len(events)
    assert skipped == 0

    imported, skipped = load_dividends(db, events, commit=True)
    assert imported == 0
    assert skipped == len(events)

    saved = list(db.scalars(
        select(PortfolioLedgerEvent).where(
            PortfolioLedgerEvent.notes.like(f"{SOURCE_PREFIX}%")
        )
    ))
    assert len(saved) == len(events)
    assert all(event.tax_source == "estimated_from_gross" for event in saved)
    assert all("broker cash statement unavailable" in event.notes for event in saved)
    assert all(event.occurred_at.hour == 12 for event in saved)