from datetime import date, datetime
from decimal import Decimal

from models import PortfolioAnnualTax, PortfolioCashFlow, PortfolioLedgerEvent
from services.portfolio_performance import cash_balances, portfolio_performance


def test_cash_flow_api_and_reconstructed_balance(client, db):
    response = client.post("/portfolio-ledger/cash-flows", json={
        "direction": "DEPOSIT", "broker": " bos ", "account_type": "STANDARD",
        "amount": "1000", "currency": "PLN", "occurred_at": "2024-01-01T10:00:00Z",
    })
    assert response.status_code == 201
    assert response.json()["broker"] == "BOS"
    assert response.json()["fx_rate_to_base"] == "1"
    assert client.get("/portfolio-ledger/cash-flows").json()["total"] == 1
    assert cash_balances(db) == {("BOS", "STANDARD", "PLN"): Decimal("1000")}


def test_cash_flow_requires_explicit_foreign_fx_and_rejects_bad_fields(client):
    base = {
        "direction": "DEPOSIT", "broker": "BOS", "account_type": "STANDARD",
        "amount": "1000", "currency": "EUR", "occurred_at": "2024-01-01T10:00:00Z",
    }
    assert client.post("/portfolio-ledger/cash-flows", json=base).status_code == 422
    assert client.post(
        "/portfolio-ledger/cash-flows", json={**base, "fx_rate_to_base": "4.3"},
    ).status_code == 201
    assert client.post(
        "/portfolio-ledger/cash-flows",
        json={**base, "direction": "TRANSFER", "fx_rate_to_base": "4.3"},
    ).status_code == 422
    tax = {
        **base, "direction": "TAX_PAYMENT", "currency": "PLN",
        "tax_year": 2024, "amount": "19",
    }
    assert client.post("/portfolio-ledger/cash-flows", json=tax).status_code == 201


def test_performance_endpoint_returns_typed_empty_report(client):
    response = client.get("/portfolio-ledger/performance")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"base_currency", "as_of", "rolling_365_days", "annual"}
    assert body["rolling_365_days"]["label"] == "365 dni"
    assert body["annual"][0]["label"].endswith("YTD")
    assert body["rolling_365_days"]["complete"] is True


def test_performance_uses_cash_trades_fifo_taxes_and_annual_xirr(db):
    db.add_all([
        PortfolioCashFlow(
            direction="DEPOSIT", broker="BOS", account_type="STANDARD",
            amount=1000, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 1, 1, 10),
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="PKO", broker="BOS", account_type="STANDARD",
            quantity=1, unit_price=100, currency="PLN", fx_rate_to_base=1,
            fee_amount=1, occurred_at=datetime(2024, 1, 2),
        ),
        PortfolioLedgerEvent(
            event_type="SELL", symbol="PKO", broker="BOS", account_type="STANDARD",
            quantity=1, unit_price=120, currency="PLN", fx_rate_to_base=1,
            fee_amount=1, occurred_at=datetime(2024, 12, 1),
        ),
        PortfolioAnnualTax(tax_year=2024, amount=1, currency="PLN"),
        PortfolioCashFlow(
            direction="TAX_PAYMENT", tax_year=2024, broker="BOS",
            account_type="STANDARD", amount=Decimal("2.42"), currency="PLN",
            fx_rate_to_base=1, occurred_at=datetime(2025, 4, 1),
        ),
    ])
    db.commit()

    report = portfolio_performance(db, as_of=date(2025, 12, 31))

    annual = report["annual"][1]
    assert annual["label"] == "2024"
    assert annual["value_start"] == 0
    assert annual["value_end"] == 1018
    assert annual["cash_value_end"] == 1018
    assert annual["holdings_value_end"] == 0
    assert annual["deposits"] == 1000
    assert annual["net_result"] == 18
    assert abs(annual["xirr"] - Decimal("0.018")) < Decimal("0.000001")
    assert annual["realized_income"] == 18
    assert annual["tax_due"] == Decimal("3.42")
    assert annual["tax_paid"] == Decimal("2.42")
    assert annual["tax_remaining"] == Decimal("1.00")
    assert annual["complete"] is True


def test_performance_marks_reinvested_dividend_as_cash_used_for_purchase(db):
    db.add_all([
        PortfolioCashFlow(
            direction="DEPOSIT", broker="BOS", account_type="STANDARD",
            amount=100, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 1, 1),
        ),
        PortfolioLedgerEvent(
            event_type="DIVIDEND", symbol="PKO", broker="BOS", account_type="STANDARD",
            gross_amount=10, tax_amount=1, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 2, 1),
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="PKO", broker="BOS", account_type="STANDARD",
            quantity=1, unit_price=10, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2024, 2, 2),
        ),
    ])
    db.commit()

    balances = cash_balances(db, at=datetime(2024, 12, 31, 23, 59, 59))

    assert balances[("BOS", "STANDARD", "PLN")] == Decimal("99")
