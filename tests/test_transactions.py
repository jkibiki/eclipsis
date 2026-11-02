from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models import Portfolio, PriceHistory, Transaction


HOLDING = {
    "symbol": "VWCE",
    "name": "Vanguard FTSE All-World",
    "quantity": "10",
    "avg_purchase_price": "100.00",
    "currency": "EUR",
}


def transaction(**overrides: object) -> dict[str, object]:
    return {
        "symbol": "VWCE",
        "transaction_type": "BUY",
        "quantity": "5",
        "price": "130.00",
        "date": "2026-09-30T10:00:00",
        **overrides,
    }


@pytest.fixture
def holding(client: TestClient) -> dict[str, object]:
    response = client.post("/portfolio", json=HOLDING)
    assert response.status_code == 201
    return response.json()


def get_holding(client: TestClient) -> dict[str, object]:
    return client.get("/portfolio/VWCE").json()


def test_buy_records_transaction_and_updates_holding(
    client: TestClient, holding: dict[str, object]
) -> None:
    response = client.post(
        "/transactions", json=transaction(symbol=" vwce ", transaction_type="buy")
    )

    assert response.status_code == 201
    body = response.json()
    assert body["portfolio_id"] == holding["id"]
    assert body["symbol"] == "VWCE"
    assert body["transaction_type"] == "BUY"
    assert body["quantity"] == "5.0000"
    assert body["price"] == "130.0000"
    assert body["total"] == "650.00"
    assert body["currency"] == "EUR"
    assert body["date"] == "2026-09-30T10:00:00"

    updated = get_holding(client)
    assert updated["quantity"] == "15.0000"
    # (10 * 100 + 5 * 130) / 15 = 110
    assert updated["avg_purchase_price"] == "110.0000"


def test_buy_rounds_average_price_half_up(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    client.post("/transactions", json=transaction(quantity="1", price="100.01"))
    client.post("/transactions", json=transaction(quantity="1", price="100.01"))

    # (10 * 100 + 2 * 100.01) / 12 = 100.001666... -> 100.0017
    assert get_holding(client)["avg_purchase_price"] == "100.0017"

    client.post("/transactions", json=transaction(quantity="0.5", price="200.00"))
    # The stored four-decimal average is used for the next purchase.
    assert get_holding(client)["avg_purchase_price"] == "104.0016"


def test_total_uses_decimal_rounding(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    response = client.post(
        "/transactions",
        json=transaction(quantity="0.3333", price="0.10"),
    )

    assert response.status_code == 201
    # 0.03333 -> 0.03, no binary floating point artefacts.
    assert response.json()["total"] == "0.03"


def test_sell_reduces_quantity_and_keeps_average_price(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    response = client.post(
        "/transactions",
        json=transaction(transaction_type="SELL", quantity="4", price="150.00"),
    )

    assert response.status_code == 201
    assert response.json()["total"] == "600.00"
    updated = get_holding(client)
    assert updated["quantity"] == "6.0000"
    assert updated["avg_purchase_price"] == "100.0000"


def test_sell_entire_position_keeps_holding_and_history(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    response = client.post(
        "/transactions",
        json=transaction(transaction_type="SELL", quantity="10"),
    )

    assert response.status_code == 201
    assert get_holding(client)["quantity"] == "0.0000"
    assert client.delete("/portfolio/VWCE").status_code == 409
    assert client.get("/transactions").json()["total"] == 1


def test_oversell_is_rejected_without_side_effects(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    response = client.post(
        "/transactions",
        json=transaction(transaction_type="SELL", quantity="10.0001"),
    )

    assert response.status_code == 409
    assert get_holding(client)["quantity"] == "10.0000"
    assert client.get("/transactions").json()["total"] == 0


def test_dividend_does_not_change_holding(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    response = client.post(
        "/transactions",
        json=transaction(transaction_type="DIVIDEND", quantity="10", price="0.45"),
    )

    assert response.status_code == 201
    assert response.json()["total"] == "4.50"
    updated = get_holding(client)
    assert updated["quantity"] == "10.0000"
    assert updated["avg_purchase_price"] == "100.0000"


def test_fractional_buy_preserves_four_places_and_rounds_money_to_cents(client, holding):
    response = client.post("/transactions", json=transaction(quantity="0.1234", price="130.5678"))
    assert response.status_code == 201
    assert response.json()["quantity"] == "0.1234"
    assert response.json()["price"] == "130.5678"
    assert response.json()["total"] == "16.11"
    updated = get_holding(client)
    assert updated["quantity"] == "10.1234"
    assert updated["avg_purchase_price"] == "100.3726"


def test_unknown_holding_returns_not_found(client: TestClient) -> None:
    response = client.post("/transactions", json=transaction(symbol="MISSING"))

    assert response.status_code == 404
    assert response.json()["detail"] == "Portfolio holding not found"


def test_currency_must_match_holding(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    explicit = client.post("/transactions", json=transaction(currency="eur"))
    assert explicit.status_code == 201
    assert explicit.json()["currency"] == "EUR"

    mismatch = client.post("/transactions", json=transaction(currency="PLN"))
    assert mismatch.status_code == 422
    assert "EUR" in mismatch.json()["detail"]
    assert get_holding(client)["quantity"] == "15.0000"


def test_date_defaults_to_now_and_timezone_is_normalized(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    before = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    defaulted = client.post("/transactions", json=transaction(date=None))
    assert defaulted.status_code == 201
    assert datetime.fromisoformat(defaulted.json()["date"]) >= before

    aware = client.post(
        "/transactions", json=transaction(date="2026-09-30T12:00:00+02:00")
    )
    assert aware.status_code == 201
    assert aware.json()["date"] == "2026-09-30T10:00:00"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("symbol", ""),
        ("transaction_type", "TRANSFER"),
        ("transaction_type", None),
        ("quantity", "0"),
        ("quantity", "-1"),
        ("quantity", "0.00001"),
        ("quantity", "1000000000"),
        ("quantity", "NaN"),
        ("quantity", "Infinity"),
        ("quantity", "abc"),
        ("price", "-0.01"),
        ("price", "1.00001"),
        ("price", None),
        ("currency", "EURO"),
        ("currency", "E1R"),
        ("date", "not-a-date"),
    ],
)
def test_create_validates_transaction(
    client: TestClient, holding: dict[str, object], field: str, value: object
) -> None:
    del holding
    response = client.post("/transactions", json=transaction(**{field: value}))

    assert response.status_code == 422
    assert client.get("/transactions").json()["total"] == 0
    assert get_holding(client)["quantity"] == "10.0000"


def test_future_date_is_rejected(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)

    response = client.post(
        "/transactions", json=transaction(date=tomorrow.isoformat())
    )

    assert response.status_code == 422


def test_resulting_quantity_overflow_is_rejected(client: TestClient) -> None:
    client.post("/portfolio", json={**HOLDING, "quantity": "999999999"})

    response = client.post("/transactions", json=transaction(quantity="1"))

    assert response.status_code == 422
    assert get_holding(client)["quantity"] == "999999999.0000"


def test_list_filters_and_orders_by_date(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    client.post("/portfolio", json={**HOLDING, "symbol": "CSPX"})
    client.post("/transactions", json=transaction(date="2026-09-02T00:00:00"))
    client.post(
        "/transactions",
        json=transaction(
            transaction_type="SELL", quantity="1", date="2026-09-01T00:00:00"
        ),
    )
    client.post(
        "/transactions",
        json=transaction(symbol="CSPX", date="2026-09-03T00:00:00"),
    )

    listed = client.get("/transactions").json()
    assert listed["total"] == 3
    assert [item["date"][:10] for item in listed["items"]] == [
        "2026-09-01",
        "2026-09-02",
        "2026-09-03",
    ]

    vwce = client.get("/transactions", params={"symbol": "vwce"}).json()
    assert vwce["total"] == 2
    assert {item["symbol"] for item in vwce["items"]} == {"VWCE"}

    sells = client.get("/transactions", params={"transaction_type": "SELL"}).json()
    assert sells["total"] == 1
    assert sells["items"][0]["transaction_type"] == "SELL"

    invalid = client.get("/transactions", params={"transaction_type": "X"})
    assert invalid.status_code == 422


def test_get_and_update_notes(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    created = client.post("/transactions", json=transaction(notes="first")).json()

    fetched = client.get(f"/transactions/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == created

    updated = client.patch(
        f"/transactions/{created['id']}", json={"notes": "corrected"}
    )
    assert updated.status_code == 200
    assert updated.json() == {**created, "notes": "corrected"}

    cleared = client.patch(f"/transactions/{created['id']}", json={"notes": None})
    assert cleared.status_code == 200
    assert cleared.json()["notes"] is None


@pytest.mark.parametrize(
    "payload",
    [{"quantity": "1"}, {"price": "1.00"}, {"notes": "x", "total": "0"}, {}],
)
def test_financial_fields_are_immutable(
    client: TestClient, holding: dict[str, object], payload: dict[str, object]
) -> None:
    del holding
    created = client.post("/transactions", json=transaction()).json()

    response = client.patch(f"/transactions/{created['id']}", json=payload)

    assert response.status_code == 422
    assert client.get(f"/transactions/{created['id']}").json() == created


def test_transactions_cannot_be_deleted(
    client: TestClient, holding: dict[str, object]
) -> None:
    del holding
    created = client.post("/transactions", json=transaction()).json()

    response = client.delete(f"/transactions/{created['id']}")

    assert response.status_code == 405
    assert client.get(f"/transactions/{created['id']}").status_code == 200


@pytest.mark.parametrize("method", ["get", "patch"])
def test_missing_transaction_returns_not_found(
    client: TestClient, method: str
) -> None:
    kwargs = {"json": {"notes": "x"}} if method == "patch" else {}

    response = getattr(client, method)("/transactions/999", **kwargs)

    assert response.status_code == 404


def test_transaction_requires_existing_portfolio(db: Session) -> None:
    db.add(
        Transaction(
            portfolio_id=999,
            symbol="VWCE",
            transaction_type="BUY",
            quantity=Decimal("1"),
            price=Decimal("1.00"),
            total=Decimal("1.00"),
            currency="EUR",
            date=datetime(2026, 9, 30),
        )
    )

    with pytest.raises(IntegrityError):
        db.commit()


def test_price_history_requires_existing_instrument_when_linked(db: Session) -> None:
    db.add(
        PriceHistory(
            symbol="MISSING", timestamp=datetime(2026, 9, 30), price=Decimal("1.00"),
            source="test", instrument_id=999,
        )
    )

    with pytest.raises(IntegrityError):
        db.commit()


def test_transactions_reference_holding_in_database(
    client: TestClient, db: Session, holding: dict[str, object]
) -> None:
    client.post("/transactions", json=transaction())
    client.post("/transactions", json=transaction(transaction_type="SELL"))

    count = db.scalar(
        select(func.count())
        .select_from(Transaction)
        .join(Portfolio, Transaction.portfolio_id == Portfolio.id)
        .where(Portfolio.id == holding["id"], Portfolio.symbol == "VWCE")
    )
    assert count == 2
    stored = db.scalar(select(Portfolio).where(Portfolio.symbol == "VWCE"))
    assert stored.quantity == Decimal("10")
