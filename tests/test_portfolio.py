from datetime import datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Portfolio, Transaction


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
    assert updated.json()["quantity"] == "12.000000"
    assert updated.json()["avg_purchase_price"] == "105.00"
    assert updated.json()["notes"] == "Long term"

    deleted = client.delete("/portfolio/VWCE")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get("/portfolio/VWCE").status_code == 404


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
        ("quantity", "0.0000001"),
        ("avg_purchase_price", "1.001"),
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
