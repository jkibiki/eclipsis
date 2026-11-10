from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select

from models import PortfolioLedgerEvent, PriceHistory
from scripts.revalue_etfw20l_benchmark import (
    BENCHMARK_PRICE_SOURCE,
    BOUNDARY_INDEX_CLOSES,
    ESTIMATED_GROSS_PLN,
    LIQUIDATION_UNIT_PRICE_PLN,
    boundary_price,
    revalue,
)


def test_wig20tr_estimate_updates_only_the_synthetic_etf_sale_idempotently(db):
    event = PortfolioLedgerEvent(
        event_type="SELL",
        symbol="ETFW20L",
        broker="MBANK",
        account_type="STANDARD",
        quantity=Decimal("20"),
        unit_price=Decimal("55.10"),
        gross_amount=None,
        fee_amount=Decimal("0"),
        commission_currency="EUR",
        commission_fx_rate_to_base=Decimal("4.5752"),
        currency="EUR",
        fx_rate_to_base=Decimal("4.5752"),
        occurred_at=datetime(2021, 5, 5),
        notes=(
            "eMakler source_id=etfw20l-liquidation-estimate-2021-05-05; "
            "old NAV estimate"
        ),
    )
    db.add(event)
    db.commit()
    event_id = event.id

    preview = revalue(db, commit=False)
    assert preview["changed"] is True
    assert preview["unit_price_pln"] == LIQUIDATION_UNIT_PRICE_PLN
    assert preview["estimated_gross_pln"] == ESTIMATED_GROSS_PLN
    assert preview["boundary_quotes_added"] == len(BOUNDARY_INDEX_CLOSES)
    assert db.scalar(select(PriceHistory.id)) is None
    unchanged = db.get(PortfolioLedgerEvent, event_id)
    assert unchanged.currency == "EUR"
    assert unchanged.unit_price == Decimal("55.1000")

    committed = revalue(db, commit=True)
    assert committed["changed"] is True
    saved = db.get(PortfolioLedgerEvent, event_id)
    assert saved.currency == "PLN"
    assert saved.fx_rate_to_base == Decimal("1.000000000000")
    assert saved.unit_price == LIQUIDATION_UNIT_PRICE_PLN
    assert "benchmark=WIG20TR" in saved.notes
    assert db.scalar(select(PriceHistory.id)) is not None
    quotes = list(db.scalars(
        select(PriceHistory).where(
            PriceHistory.symbol == "ETFW20L",
            PriceHistory.source == BENCHMARK_PRICE_SOURCE,
        ).order_by(PriceHistory.trading_date)
    ))
    assert len(quotes) == len(BOUNDARY_INDEX_CLOSES)
    assert boundary_price(BOUNDARY_INDEX_CLOSES[date(2015, 12, 30)]) == quotes[0].price

    repeated = revalue(db, commit=True)
    assert repeated["changed"] is False
    assert repeated["boundary_quotes_added"] == 0
    assert repeated["boundary_quotes_total"] == len(BOUNDARY_INDEX_CLOSES)
    assert repeated["estimated_gross_pln"] == Decimal("5290.23")
    assert len(list(db.scalars(select(PortfolioLedgerEvent)))) == 1