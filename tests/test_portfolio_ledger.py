from fastapi.testclient import TestClient
from pathlib import Path
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from models import PortfolioLedgerEvent, upgrade_portfolio_ledger
from prices.service import tracked_symbols
from scripts.import_portfolio_ledger import load_initial, read_events


def event(**overrides: object) -> dict[str, object]:
    return {
        "event_type": "BUY",
        "symbol": "VWCE",
        "quantity": "10",
        "unit_price": "100",
        "currency": "PLN",
        "occurred_at": "2024-01-02T10:00:00Z",
        **overrides,
    }


def post_event(client: TestClient, **overrides: object):
    return client.post("/portfolio-ledger/events", json=event(**overrides))


def test_ledger_keeps_legacy_portfolio_unchanged_and_calculates_fifo(client):
    legacy = client.post(
        "/portfolio",
        json={
            "symbol": "VWCE", "quantity": "2", "avg_purchase_price": "90",
            "currency": "PLN",
        },
    ).json()

    bought = post_event(
        client, fee_amount="1", tax_amount="2",
    )
    sold = post_event(
        client,
        event_type="SELL",
        quantity="4",
        unit_price="150",
        fee_amount="0.5",
        tax_amount="1",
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
    assert position["cost_basis_base"] == "601.80"
    assert position["realized_gain_base"] == "197.30"
    assert position["dividends_net_base"] == "9.00"
    assert position["fees_base"] == "1.50"
    assert position["taxes_base"] == "4.00"

    current_legacy = client.get("/portfolio/VWCE").json()
    assert current_legacy["id"] == legacy["id"]
    assert current_legacy["quantity"] == "2.0000"


def test_ledger_converts_costs_and_proceeds_using_recorded_fx(client):
    bought = post_event(
        client, currency="USD", fx_rate_to_base="4", fee_amount="1",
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
        "event_type,symbol,quantity,unit_price,currency,occurred_at\n"
        "BUY,PKO,0.1,10,PLN,2012-01-01T00:00:00Z\n"
        "SELL,PKO,1,10,PLN,2012-02-01T00:00:00Z\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="oversells"):
        load_initial(db, read_events(path), commit=True)
    assert db.scalar(select(PortfolioLedgerEvent.id)) is None


def test_csv_reports_bad_row_and_sorts_history(tmp_path):
    path = tmp_path / "history.csv"
    path.write_text(
        "event_type,symbol,quantity,unit_price,currency,occurred_at\n"
        "SELL,PKO,0.5,20,PLN,2012-02-01T00:00:00Z\n"
        "BUY,PKO,1,10,PLN,2012-01-01T00:00:00Z\n",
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
