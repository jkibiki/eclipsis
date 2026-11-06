from fastapi.testclient import TestClient
from pathlib import Path
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from models import PortfolioLedgerEvent, upgrade_portfolio_ledger
from prices.service import tracked_symbols
from scripts.import_portfolio_ledger import load_initial, read_events
from services.portfolio_ledger import summarize_ledger


def event(**overrides: object) -> dict[str, object]:
    return {
        "event_type": "BUY",
        "symbol": "VWCE",
        "broker": "BROKER A",
        "account_type": "STANDARD",
        "quantity": "10",
        "unit_price": "100",
        "currency": "PLN",
        "occurred_at": "2024-01-02T10:00:00Z",
        **overrides,
    }


def post_event(client: TestClient, **overrides: object):
    return client.post("/portfolio-ledger/events", json={
        key: value for key, value in event(**overrides).items() if value is not None
    })


def test_ledger_keeps_legacy_portfolio_unchanged_and_calculates_fifo(client):
    legacy = client.post(
        "/portfolio",
        json={
            "symbol": "VWCE", "quantity": "2", "avg_purchase_price": "90",
            "currency": "PLN",
        },
    ).json()

    bought = post_event(
        client, commission_amount="1",
    )
    sold = post_event(
        client,
        event_type="SELL",
        quantity="4",
        unit_price="150",
        commission_amount="0.5",
        occurred_at="2024-02-02T10:00:00Z",
    )
    dividend = post_event(
        client,
        event_type="DIVIDEND",
        quantity=None,
        unit_price=None,
        gross_amount="10",
        tax_amount="1",
        occurred_at="2024-03-02T10:00:00Z",
    )

    assert bought.status_code == sold.status_code == dividend.status_code == 201
    summary = client.get("/portfolio-ledger/summary").json()
    position = summary["positions"][0]
    assert position["quantity"] == "6.00000000"
    assert position["cost_basis_base"] == "600.60"
    assert position["realized_gain_base"] == "199.10"
    assert position["dividends_net_base"] == "9.00"
    assert position["fees_base"] == "1.50"
    assert position["taxes_base"] == "1.00"

    current_legacy = client.get("/portfolio/VWCE").json()
    assert current_legacy["id"] == legacy["id"]
    assert current_legacy["quantity"] == "2.0000"


def test_ledger_converts_costs_and_proceeds_using_recorded_fx(client):
    bought = post_event(
        client, currency="USD", fx_rate_to_base="4", commission_amount="1",
    )
    sold = post_event(
        client,
        event_type="SELL",
        quantity="5",
        unit_price="110",
        currency="USD",
        fx_rate_to_base="4",
        occurred_at="2024-02-02T10:00:00Z",
    )

    assert bought.status_code == sold.status_code == 201
    position = client.get("/portfolio-ledger/summary").json()["positions"][0]
    assert position["quantity"] == "5.00000000"
    assert position["cost_basis_base"] == "2002.00"
    assert position["realized_gain_base"] == "198.00"


def test_ledger_requires_fx_for_non_base_currency(client):
    response = post_event(client, currency="USD")

    assert response.status_code == 422
    assert "fx_rate_to_base is required" in response.json()["detail"]
    assert client.get("/portfolio-ledger/events").json()["total"] == 0


def test_ledger_rejects_oversell_without_persisting_event(client):
    post_event(client)
    response = post_event(
        client,
        event_type="SELL",
        quantity="11",
        unit_price="100",
        occurred_at="2024-02-02T10:00:00Z",
    )

    assert response.status_code == 409
    assert "oversells VWCE" in response.json()["detail"]
    assert client.get("/portfolio-ledger/events").json()["total"] == 1


def test_ledger_validates_event_shape_and_is_append_only(client):
    invalid = post_event(client, event_type="DIVIDEND")
    assert invalid.status_code == 422

    created = post_event(client)
    assert created.status_code == 201
    event_id = created.json()["id"]
    assert client.patch(f"/portfolio-ledger/events/{event_id}", json={}).status_code == 404
    assert client.delete(f"/portfolio-ledger/events/{event_id}").status_code == 404


def test_opening_balance_and_excess_price_precision_are_rejected(client):
    assert post_event(client, event_type="OPENING_BALANCE").status_code == 422
    assert post_event(client, unit_price="12.12345").status_code == 422
    assert post_event(client, quantity="0.12345678", unit_price="12.1234").status_code == 201


def test_fractional_lots_partial_sale_and_repurchase(client, db):
    assert post_event(client, quantity="1.25", unit_price="10.1234").status_code == 201
    assert post_event(client, quantity="0.75", unit_price="20.5678",
                      occurred_at="2024-02-01T00:00:00Z").status_code == 201
    assert post_event(client, event_type="SELL", quantity="1.5", unit_price="30",
                      occurred_at="2024-03-01T00:00:00Z").status_code == 201
    position = client.get("/portfolio-ledger/summary").json()["positions"][0]
    assert Decimal(position["quantity"]) == Decimal("0.5")
    assert position["cost_basis_base"] == "10.28"
    assert position["realized_gain_base"] == "27.20"
    assert "VWCE" in tracked_symbols(db)
    assert post_event(client, event_type="SELL", quantity="0.5", unit_price="30",
                      occurred_at="2024-04-01T00:00:00Z").status_code == 201
    assert "VWCE" not in tracked_symbols(db)
    assert post_event(client, quantity="0.125", unit_price="12.3456",
                      occurred_at="2024-05-01T00:00:00Z").status_code == 201
    assert "VWCE" in tracked_symbols(db)


def test_closed_ledger_overrides_stale_legacy_but_watchlist_still_tracks(client, db):
    client.post("/portfolio", json={
        "symbol": "VWCE", "quantity": "10", "avg_purchase_price": "100",
    })
    post_event(client)
    post_event(client, event_type="SELL", occurred_at="2024-02-01T00:00:00Z")
    assert "VWCE" not in tracked_symbols(db)
    client.post("/watchlist", json={"symbol": "VWCE"})
    assert "VWCE" in tracked_symbols(db)


def test_initial_load_dry_run_commit_and_duplicate_guard(db):
    path = Path(__file__).parents[1] / "docs/examples/portfolio-ledger-init.csv"
    events = read_events(path)
    assert load_initial(db, events, commit=False) == 5
    assert db.scalar(select(PortfolioLedgerEvent.id)) is None
    assert load_initial(db, events, commit=True) == 5
    with pytest.raises(ValueError, match="empty ledger"):
        load_initial(db, events, commit=True)
    assert len(list(db.scalars(select(PortfolioLedgerEvent)))) == 5


def test_initial_load_invalid_history_rolls_back_entire_batch(db, tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text(
        "event_type,symbol,broker,account_type,quantity,unit_price,currency,occurred_at\n"
        "BUY,PKO,BROKER A,STANDARD,0.1,10,PLN,2012-01-01T00:00:00Z\n"
        "SELL,PKO,BROKER A,STANDARD,1,10,PLN,2012-02-01T00:00:00Z\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="oversells"):
        load_initial(db, read_events(path), commit=True)
    assert db.scalar(select(PortfolioLedgerEvent.id)) is None


def test_csv_reports_bad_row_and_sorts_history(tmp_path):
    path = tmp_path / "history.csv"
    path.write_text(
        "event_type,symbol,broker,account_type,quantity,unit_price,currency,occurred_at\n"
        "SELL,PKO,BROKER A,STANDARD,0.5,20,PLN,2012-02-01T00:00:00Z\n"
        "BUY,PKO,BROKER A,STANDARD,1,10,PLN,2012-01-01T00:00:00Z\n",
        encoding="utf-8",
    )
    assert read_events(path)[0].event_type == "BUY"
    path.write_text("event_type,symbol\nBUY,PKO\n", encoding="utf-8")
    with pytest.raises(ValueError, match="CSV line 2"):
        read_events(path)


def test_ledger_upgrade_is_idempotent(session_factory):
    engine = session_factory.kw["bind"]
    upgrade_portfolio_ledger(engine)
    upgrade_portfolio_ledger(engine)


def test_ledger_upgrade_refuses_old_opening_history(session_factory):
    engine = session_factory.kw["bind"]
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE portfolio_ledger_events"))
        connection.execute(text(
            "CREATE TABLE portfolio_ledger_events (id INTEGER PRIMARY KEY, event_type TEXT)"
        ))
        connection.execute(text(
            "INSERT INTO portfolio_ledger_events VALUES (1, 'OPENING_BALANCE')"
        ))
    with pytest.raises(ValueError, match="replace them with actual"):
        upgrade_portfolio_ledger(engine)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM portfolio_ledger_events")) == 1


def test_separate_fee_currencies_affect_fifo_once(client):
    response = post_event(
        client, currency="USD", fx_rate_to_base="4",
        commission_amount="2", commission_currency="EUR",
        commission_fx_rate_to_base="4.5",
        fx_fee_amount="3", fx_fee_currency="PLN",
    )
    assert response.status_code == 201
    assert response.json()["commission_amount"] == "2.00000000"
    assert "fee_amount" not in response.json()
    assert post_event(
        client, event_type="SELL", currency="USD", fx_rate_to_base="4",
        quantity="5", unit_price="110", commission_amount="1",
        fx_fee_amount="2", fx_fee_currency="PLN",
        occurred_at="2024-02-01T00:00:00Z",
    ).status_code == 201
    position = client.get("/portfolio-ledger/summary").json()["positions"][0]
    assert position["cost_basis_base"] == "2006.00"
    assert position["realized_gain_base"] == "188.00"
    assert position["commissions_base"] == "13.00"
    assert position["fx_fees_base"] == "5.00"
    assert position["fees_base"] == "18.00"


def test_polish_dividend_net_reconstructs_tax_and_preserves_net(client):
    response = post_event(
        client, event_type="DIVIDEND", quantity=None, unit_price=None,
        net_amount="81",
    )
    assert response.status_code == 201
    body = response.json()
    assert Decimal(body["gross_amount"]) == 100
    assert Decimal(body["tax_amount"]) == 19
    assert Decimal(body["net_amount"]) == 81
    assert body["tax_source"] == "estimated_from_net"
    assert Decimal(body["withholding_rate"]) == Decimal("0.19")
    assert client.get("/portfolio-ledger/summary").json()["positions"][0]["dividends_net_base"] == "81.00"


def test_foreign_net_dividend_requires_explicit_rate_and_rounds(client):
    payload = dict(
        event_type="DIVIDEND", quantity=None, unit_price=None,
        currency="USD", fx_rate_to_base="4", net_amount="1.00",
    )
    assert post_event(client, **payload).status_code == 422
    response = post_event(client, **payload, withholding_rate="0.15")
    assert response.status_code == 201
    assert Decimal(response.json()["gross_amount"]) == Decimal("1.18")
    assert Decimal(response.json()["tax_amount"]) == Decimal("0.18")
    assert Decimal(response.json()["net_amount"]) == Decimal("1.00")


@pytest.mark.parametrize("overrides", [
    {"fee_amount": "1"},
    {"tax_amount": "19"},
    {"fx_fee_amount": "1"},
    {"commission_amount": "1", "commission_currency": "EUR"},
    {"commission_fx_rate_to_base": "4"},
    {"fx_fee_rate_to_base": "4"},
])
def test_invalid_cost_contract_is_rejected_atomically(client, overrides):
    assert post_event(client, **overrides).status_code == 422
    assert client.get("/portfolio-ledger/events").json()["total"] == 0


@pytest.mark.parametrize("overrides", [
    {"gross_amount": "100", "net_amount": "81", "tax_amount": "19"},
    {"net_amount": "81", "tax_amount": "19"},
    {"gross_amount": "100", "tax_amount": "101"},
    {"gross_amount": "100"},
    {"net_amount": "81", "withholding_rate": "1"},
])
def test_conflicting_dividend_inputs_are_rejected(client, overrides):
    assert post_event(
        client, event_type="DIVIDEND", quantity=None, unit_price=None, **overrides,
    ).status_code == 422


def test_csv_uses_same_net_dividend_and_fee_contract(db, tmp_path):
    path = tmp_path / "fees.csv"
    path.write_text(
        "event_type,symbol,broker,account_type,quantity,unit_price,net_amount,currency,fx_rate_to_base,"
        "commission_amount,fx_fee_amount,fx_fee_currency,occurred_at\n"
        "BUY,PKO,BROKER A,STANDARD,0.1234,10.1234,,USD,4,1,2,PLN,2012-01-01T00:00:00Z\n"
        "DIVIDEND,PKO,BROKER A,STANDARD,,,8.10,PLN,1,0,0,,2012-02-01T00:00:00Z\n",
        encoding="utf-8",
    )
    assert load_initial(db, read_events(path), commit=True) == 2
    dividend = db.scalar(select(PortfolioLedgerEvent).where(
        PortfolioLedgerEvent.event_type == "DIVIDEND",
    ))
    assert dividend.tax_source == "estimated_from_net"
    assert dividend.tax_amount == Decimal("1.90")


def test_fee_upgrade_preserves_old_amounts_and_projections(session_factory):
    engine = session_factory.kw["bind"]
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE portfolio_ledger_events"))
        connection.execute(text(
            "CREATE TABLE portfolio_ledger_events (id INTEGER PRIMARY KEY, "
            "event_type VARCHAR(24), symbol VARCHAR(20), quantity NUMERIC(24,8), "
            "unit_price NUMERIC(24,8), gross_amount NUMERIC(24,8), fee_amount NUMERIC(24,8), "
            "tax_amount NUMERIC(24,8), currency VARCHAR(3), fx_rate_to_base NUMERIC(24,12), "
            "occurred_at TIMESTAMP, notes TEXT, created_at TIMESTAMP)"
        ))
        connection.execute(text(
            "INSERT INTO portfolio_ledger_events "
            "(id,event_type,symbol,quantity,unit_price,fee_amount,tax_amount,currency,"
            "fx_rate_to_base,occurred_at,created_at) VALUES "
            "(1,'BUY','PKO',1,10,2,1,'USD',4,'2012-01-01','2012-01-01')"
        ))
    upgrade_portfolio_ledger(engine)
    upgrade_portfolio_ledger(engine)
    with session_factory() as db:
        old = db.scalar(select(PortfolioLedgerEvent))
        assert old.fee_amount == 2
        assert old.tax_amount == 1
        assert old.fx_fee_amount == 0
        assert old.tax_source == "reported"
        position = summarize_ledger([old]).positions[0]
        assert position.cost_basis_base == Decimal("52.00")
        assert position.commissions_base == Decimal("8.00")


def test_net_dividend_overflow_rejected_without_writes(client):
    response = post_event(
        client, event_type="DIVIDEND", quantity=None, unit_price=None,
        net_amount="9999999999999999.00",
    )
    assert response.status_code == 422
    assert client.get("/portfolio-ledger/events").json()["total"] == 0


def test_trade_schema_and_response_have_no_tax_fields(client):
    response = post_event(client)
    assert response.status_code == 201
    assert "tax_amount" not in response.json()
    assert "tax_source" not in response.json()
    assert post_event(client, tax_amount="0").status_code == 422
    assert post_event(client, tax_amount="19").status_code == 422
    schema = client.get("/openapi.json").json()["components"]["schemas"]["LedgerTradeCreate"]
    assert "tax_amount" not in schema["properties"]


def test_annual_tax_is_separate_from_fifo_and_dividends(client):
    post_event(client)
    before = client.get("/portfolio-ledger/summary").json()["positions"]
    response = client.post("/portfolio-ledger/annual-taxes", json={
        "tax_year": 2024, "amount": "38.00", "notes": "Annual PIT settlement",
    })
    assert response.status_code == 201
    assert response.json()["currency"] == "PLN"
    assert response.json()["amount"] == "38.00"
    assert client.get("/portfolio-ledger/annual-taxes").json()["total"] == 1
    assert client.get("/portfolio-ledger/summary").json()["positions"] == before
    assert client.post("/portfolio-ledger/annual-taxes", json={
        "tax_year": 2024, "amount": "38.00",
    }).status_code == 409


@pytest.mark.parametrize("payload", [
    {"tax_year": 9999, "amount": "1"},
    {"tax_year": 2024, "amount": "-1"},
    {"tax_year": 2024, "amount": "1.123"},
    {"tax_year": 2024, "amount": "1", "symbol": "PKO"},
])
def test_annual_tax_validation(client, payload):
    assert client.post("/portfolio-ledger/annual-taxes", json=payload).status_code == 422


def test_fifo_is_separate_per_broker_and_ike(client, db):
    assert post_event(client, broker=" broker a ", quantity="1", unit_price="10").status_code == 201
    assert post_event(client, broker="BROKER B", quantity="1", unit_price="20").status_code == 201
    assert post_event(client, account_type="IKE", quantity="1", unit_price="30").status_code == 201
    assert post_event(
        client, event_type="SELL", quantity="1", unit_price="40",
        occurred_at="2024-02-01T00:00:00Z",
    ).status_code == 201
    assert post_event(
        client, event_type="SELL", quantity="0.1", unit_price="40",
        occurred_at="2024-03-01T00:00:00Z",
    ).status_code == 409
    positions = client.get("/portfolio-ledger/summary").json()["positions"]
    grouped = {(item["broker"], item["account_type"]): item for item in positions}
    assert grouped[("BROKER A", "STANDARD")]["realized_gain_base"] == "30.00"
    assert grouped[("BROKER B", "STANDARD")]["cost_basis_base"] == "20.00"
    assert grouped[("BROKER A", "IKE")]["cost_basis_base"] == "30.00"
    assert "VWCE" in tracked_symbols(db)
    assert client.get("/portfolio-ledger/events", params={
        "broker": "broker a", "account_type": "IKE",
    }).json()["total"] == 1
    assert len(client.get("/portfolio-ledger/summary", params={
        "broker": "BROKER B",
    }).json()["positions"]) == 1


def test_ike_net_dividend_has_no_automatic_polish_withholding(client):
    response = post_event(
        client, event_type="DIVIDEND", quantity=None, unit_price=None,
        account_type="IKE", net_amount="81",
    )
    assert response.status_code == 201
    assert Decimal(response.json()["gross_amount"]) == 81
    assert Decimal(response.json()["tax_amount"]) == 0
    assert Decimal(response.json()["withholding_rate"]) == 0


@pytest.mark.parametrize("fields", [
    {"broker": None}, {"broker": "   "}, {"account_type": None},
    {"account_type": "IKZE"},
])
def test_broker_and_account_type_are_required(client, fields):
    assert post_event(client, **fields).status_code == 422


def test_csv_preserves_broker_and_account_fifo(db, tmp_path):
    path = tmp_path / "accounts.csv"
    path.write_text(
        "event_type,symbol,broker,account_type,quantity,unit_price,currency,occurred_at\n"
        "BUY,PKO,BROKER A,STANDARD,1,10,PLN,2012-01-01T00:00:00Z\n"
        "BUY,PKO,BROKER B,IKE,0.5,20,PLN,2012-01-01T00:00:00Z\n"
        "SELL,PKO,BROKER A,STANDARD,1,30,PLN,2012-02-01T00:00:00Z\n",
        encoding="utf-8",
    )
    assert load_initial(db, read_events(path), commit=True) == 3
    positions = summarize_ledger(db.scalars(select(PortfolioLedgerEvent))).positions
    assert [(item.broker, item.account_type, item.quantity) for item in positions] == [
        ("BROKER A", "STANDARD", Decimal("0")),
        ("BROKER B", "IKE", Decimal("0.5")),
    ]
