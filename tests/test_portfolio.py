from datetime import datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from models import Base, Portfolio, Transaction, upgrade_financial_precision


HOLDING = {
    "symbol": " vwce ",
    "name": "Vanguard FTSE All-World",
    "quantity": "10.5",
    "avg_purchase_price": "108.25",
    "currency": " eur ",
    "notes": "Long term",
}


def test_portfolio_crud(client: TestClient) -> None:
    created = client.post("/portfolio", json=HOLDING)
    assert created.status_code == 201
    assert created.json()["symbol"] == "VWCE"
    assert created.json()["currency"] == "EUR"

    listed = client.get("/portfolio")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["symbol"] == "VWCE"

    fetched = client.get("/portfolio/vwce")
    assert fetched.status_code == 200
    assert fetched.json() == created.json()

    updated = client.put(
        "/portfolio/VWCE",
        json={"quantity": "12", "avg_purchase_price": "105.00"},
    )
    assert updated.status_code == 200
    assert updated.json()["quantity"] == "12.0000"
    assert updated.json()["avg_purchase_price"] == "105.0000"
    assert updated.json()["notes"] == "Long term"

    deleted = client.delete("/portfolio/VWCE")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get("/portfolio/VWCE").status_code == 404


def test_portfolio_preserves_four_decimals_for_quantity_and_unit_price(client: TestClient) -> None:
    created = client.post("/portfolio", json={
        **HOLDING, "quantity": "1.2345", "avg_purchase_price": "108.1234",
    })
    assert created.status_code == 201
    assert created.json()["quantity"] == "1.2345"
    assert created.json()["avg_purchase_price"] == "108.1234"
    updated = client.put("/portfolio/VWCE", json={
        "quantity": "2.3456", "avg_purchase_price": "107.9876",
    })
    assert updated.status_code == 200
    assert updated.json()["quantity"] == "2.3456"
    assert updated.json()["avg_purchase_price"] == "107.9876"


@pytest.mark.parametrize("field", ["quantity", "avg_purchase_price"])
def test_portfolio_rejects_more_than_four_decimals(client: TestClient, field: str) -> None:
    response = client.post("/portfolio", json={**HOLDING, field: "1.23456"})
    assert response.status_code == 422


@pytest.mark.parametrize("quantity", ["1.2345", "1.234567"])
def test_precision_upgrade_preserves_legacy_values_or_refuses_loss(session_factory, quantity):
    engine = session_factory.kw["bind"]
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE portfolios (id INTEGER PRIMARY KEY, quantity NUMERIC(15,6), "
            "avg_purchase_price NUMERIC(15,2))"
        ))
        connection.execute(text(
            "CREATE TABLE transactions (id INTEGER PRIMARY KEY, quantity NUMERIC(15,6), "
            "price NUMERIC(15,2))"
        ))
        connection.execute(text(
            "INSERT INTO portfolios VALUES (1, CAST(:quantity AS NUMERIC), 12.34)"
        ), {"quantity": quantity})
    if quantity == "1.234567":
        with pytest.raises(ValueError, match="existing values exceed four decimal places"):
            upgrade_financial_precision(engine)
    else:
        upgrade_financial_precision(engine)
        upgrade_financial_precision(engine)
        if engine.dialect.name == "postgresql":
            fields = {column["name"]: column["type"] for column in inspect(engine).get_columns("portfolios")}
            assert (fields["quantity"].precision, fields["quantity"].scale) == (13, 4)
            assert (fields["avg_purchase_price"].precision, fields["avg_purchase_price"].scale) == (17, 4)
    with engine.connect() as connection:
        stored = connection.scalar(text("SELECT quantity FROM portfolios WHERE id=1"))
        assert Decimal(str(stored)) == Decimal(quantity)


def test_create_rejects_duplicate_symbol(client: TestClient) -> None:
    assert client.post("/portfolio", json=HOLDING).status_code == 201

    duplicate = client.post("/portfolio", json={**HOLDING, "symbol": "VWCE"})

    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Portfolio symbol already exists"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("symbol", ""),
        ("symbol", 123),
        ("symbol", "X" * 21),
        ("quantity", "0"),
        ("quantity", "-1"),
        ("avg_purchase_price", "-0.01"),
        ("currency", "EU"),
        ("currency", 123),
        ("currency", "EURO"),
        ("currency", "E1R"),
        ("quantity", "0.00001"),
        ("avg_purchase_price", "1.00001"),
        ("quantity", "NaN"),
    ],
)
def test_create_validates_holding(
    client: TestClient, field: str, value: object
) -> None:
    response = client.post("/portfolio", json={**HOLDING, field: value})

    assert response.status_code == 422


@pytest.mark.parametrize("method", ["get", "put", "delete"])
def test_missing_holding_returns_not_found(
    client: TestClient, method: str
) -> None:
    kwargs = {}
    if method == "put":
        kwargs["json"] = {
            "quantity": "1",
            "avg_purchase_price": "0",
        }

    response = getattr(client, method)("/portfolio/MISSING", **kwargs)

    assert response.status_code == 404


def test_update_can_clear_notes(client: TestClient) -> None:
    client.post("/portfolio", json=HOLDING)

    response = client.put(
        "/portfolio/VWCE",
        json={
            "quantity": "10.5",
            "avg_purchase_price": "108.25",
            "notes": None,
        },
    )

    assert response.status_code == 200
    assert response.json()["notes"] is None


def test_delete_preserves_transaction_history(
    client: TestClient, db: Session
) -> None:
    client.post("/portfolio", json=HOLDING)
    holding = db.scalar(select(Portfolio).where(Portfolio.symbol == "VWCE"))
    transaction = Transaction(
        portfolio_id=holding.id,
        symbol=holding.symbol,
        transaction_type="BUY",
        quantity=Decimal("10.5"),
        price=Decimal("108.25"),
        total=Decimal("1136.63"),
        currency="EUR",
        date=datetime.now(),
    )
    db.add(transaction)
    db.commit()

    response = client.delete("/portfolio/VWCE")

    assert response.status_code == 409
    assert "transaction history" in response.json()["detail"]
    assert client.get("/portfolio/VWCE").status_code == 200
