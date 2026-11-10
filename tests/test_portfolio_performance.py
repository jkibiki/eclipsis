from datetime import date, datetime
from decimal import Decimal

from models import Instrument, PortfolioAnnualTax, PortfolioLedgerEvent, PriceHistory
from services.portfolio_performance import portfolio_performance


def quote(db, symbol, price, day):
    timestamp = datetime.combine(day, datetime.min.time())
    db.add(PriceHistory(
        symbol=symbol, price=Decimal(price), currency="PLN",
        timestamp=timestamp, fetched_at=timestamp, source="test",
    ))


def test_performance_calculates_xirr_from_buys_and_ending_value_without_cash_entries(db):
    db.add(PortfolioLedgerEvent(
        event_type="BUY", symbol="PKO", broker="BOS", account_type="STANDARD",
        quantity=1, unit_price=1000, currency="PLN", fx_rate_to_base=1,
        occurred_at=datetime(2024, 1, 2),
    ))
    db.add(Instrument(
        symbol="PKO", name="PKO", asset_type="STOCK", currency="PLN",
    ))
    quote(db, "PKO", "1000", date(2024, 1, 2))
    quote(db, "PKO", "1100", date(2024, 12, 31))
    db.commit()

    report = portfolio_performance(db, as_of=date(2024, 12, 31))
    annual = report["annual"][0]

    assert annual["value_start"] == 0
    assert annual["value_end"] == 1100
    assert annual["deposits"] == 1000
    assert annual["withdrawals"] == 0
    assert annual["net_result"] == 100
    assert abs(annual["xirr"] - Decimal("0.1003")) < Decimal("0.0002")
    assert annual["complete"] is True


def test_performance_reports_missing_prices_for_rolling_and_annual_periods(db):
    db.add_all([
        PortfolioLedgerEvent(
            event_type="BUY", symbol="PKO", broker="BOS", account_type="STANDARD",
            quantity=1, unit_price=100, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 1, 2),
        ),
        Instrument(symbol="PKO", name="PKO", asset_type="STOCK", currency="PLN"),
    ])
    db.commit()

    report = portfolio_performance(db, as_of=date(2024, 12, 31))

    for period in (report["rolling_365_days"], report["annual"][0]):
        assert period["complete"] is False
        assert period["xirr"] is None
        assert period["missing_prices_or_fx"] == ["PKO"]


def test_performance_treats_sell_and_dividend_as_proceeds(db):
    db.add_all([
        PortfolioLedgerEvent(
            event_type="BUY", symbol="PKO", broker="BOS", account_type="STANDARD",
            quantity=1, unit_price=100, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 1, 2),
        ),
        PortfolioLedgerEvent(
            event_type="DIVIDEND", symbol="PKO", broker="BOS", account_type="STANDARD",
            gross_amount=10, tax_amount=1, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 6, 1),
        ),
        PortfolioLedgerEvent(
            event_type="SELL", symbol="PKO", broker="BOS", account_type="STANDARD",
            quantity=1, unit_price=120, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 12, 1),
        ),
        PortfolioAnnualTax(tax_year=2024, amount=3, currency="PLN"),
    ])
    db.add(Instrument(
        symbol="PKO", name="PKO", asset_type="STOCK", currency="PLN",
    ))
    quote(db, "PKO", "100", date(2024, 1, 2))
    quote(db, "PKO", "120", date(2024, 12, 1))
    db.commit()

    annual = portfolio_performance(db, as_of=date(2024, 12, 31))["annual"][0]

    assert annual["deposits"] == 100
    assert annual["withdrawals"] == 120
    assert annual["value_end"] == 0
    assert annual["net_result"] == 29
    assert annual["realized_income"] == 20
    assert annual["tax_due"] == Decimal("3.80")
    assert annual["tax_paid"] == Decimal("3")
    assert annual["tax_remaining"] == Decimal("0.80")
    assert annual["complete"] is True


def test_reinvested_dividend_offsets_buy_and_remains_in_return_calculation(db):
    db.add_all([
        PortfolioLedgerEvent(
            event_type="BUY", symbol="PKO", broker="BOS", account_type="STANDARD",
            quantity=1, unit_price=100, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 1, 2),
        ),
        PortfolioLedgerEvent(
            event_type="DIVIDEND", symbol="PKO", broker="BOS", account_type="STANDARD",
            gross_amount=10, tax_amount=0, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 6, 1),
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="PKO", broker="BOS", account_type="STANDARD",
            quantity=Decimal("0.1"), unit_price=100, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 6, 2),
        ),
    ])
    db.add(Instrument(
        symbol="PKO", name="PKO", asset_type="STOCK", currency="PLN",
    ))
    quote(db, "PKO", "100", date(2024, 1, 2))
    quote(db, "PKO", "100", date(2024, 12, 31))
    db.commit()

    annual = portfolio_performance(db, as_of=date(2024, 12, 31))["annual"][0]

    assert annual["deposits"] == 110
    assert annual["value_end"] == 110
    assert annual["net_result"] == 10
    assert annual["complete"] is True


def test_empty_portfolio_performance_endpoint_is_typed(client):
    response = client.get("/portfolio-ledger/performance")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"base_currency", "as_of", "rolling_365_days", "annual"}
    assert body["rolling_365_days"]["label"] == "365 dni"
    assert body["annual"][0]["label"].endswith("YTD")
    assert body["rolling_365_days"]["complete"] is True
