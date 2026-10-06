import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from models import WatchedInstrument


def test_list_watchlist_returns_sorted_items(client: TestClient, db: Session) -> None:
    db.add_all(
        [
            WatchedInstrument(symbol="VWCE", name="Vanguard", reason="Long term"),
            WatchedInstrument(symbol="AAPL", name="Apple", asset_type="STOCK"),
        ]
    )
    db.commit()

    response = client.get("/watchlist")

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert [item["symbol"] for item in response.json()["items"]] == ["AAPL", "VWCE"]


def test_list_empty_watchlist_returns_empty_items(client: TestClient) -> None:
    response = client.get("/watchlist")

    assert response.status_code == 200
    assert response.json() == {"total": 0, "items": []}


def test_watchlist_crud(client: TestClient) -> None:
    created = client.post(
        "/watchlist",
        json={
            "symbol": " vwce ",
            "name": " Vanguard FTSE All-World ",
            "asset_type": "ETF",
            "reason": "Long term",
        },
    )

    assert created.status_code == 201
    assert created.json()["symbol"] == "VWCE"
    assert created.json()["name"] == "Vanguard FTSE All-World"
    assert created.json()["asset_type"] == "ETF"
    assert client.get("/watchlist/vwce").json() == created.json()

    updated = client.patch(
        "/watchlist/VWCE", json={"reason": "Core holding", "name": None}
    )
    assert updated.status_code == 200
    assert updated.json()["reason"] == "Core holding"
    assert updated.json()["name"] is None
    assert client.get("/watchlist").json()["items"] == [updated.json()]

    deleted = client.delete("/watchlist/vwce")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get("/watchlist").json() == {"total": 0, "items": []}


def test_create_watchlist_rejects_duplicate_symbol(client: TestClient) -> None:
    payload = {"symbol": "VWCE"}
    assert client.post("/watchlist", json=payload).status_code == 201

    duplicate = client.post("/watchlist", json={"symbol": " vwce "})

    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Instrument is already on the watchlist"


def test_watchlist_supports_forex_symbols(client: TestClient) -> None:
    created = client.post("/watchlist", json={"symbol": "eur/usd"})
    assert created.status_code == 201
    assert created.json()["symbol"] == "EUR/USD"

    assert client.get("/watchlist/EUR/USD").json()["symbol"] == "EUR/USD"
    assert client.patch(
        "/watchlist/EUR/USD", json={"reason": "Currency pair"}
    ).status_code == 200
    assert client.delete("/watchlist/EUR/USD").status_code == 204


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"symbol": ""},
        {"symbol": "invalid symbol"},
        {"symbol": "A" * 21},
        {"symbol": "VWCE", "asset_type": "UNKNOWN"},
        {"symbol": "VWCE", "unexpected": True},
    ],
)
def test_create_watchlist_validates_payload(
    client: TestClient, payload: dict[str, object]
) -> None:
    assert client.post("/watchlist", json=payload).status_code == 422


@pytest.mark.parametrize("method", ["get", "patch", "delete"])
def test_watchlist_item_operations_return_not_found(
    client: TestClient, method: str
) -> None:
    kwargs = {"json": {"reason": "Updated"}} if method == "patch" else {}

    response = getattr(client, method)("/watchlist/MISSING", **kwargs)

    assert response.status_code == 404


def test_patch_watchlist_requires_a_field(client: TestClient) -> None:
    client.post("/watchlist", json={"symbol": "VWCE"})

    response = client.patch("/watchlist/VWCE", json={})

    assert response.status_code == 422
    assert response.json()["detail"] == "At least one field must be provided"


def test_patch_watchlist_rejects_unknown_fields(client: TestClient) -> None:
    client.post("/watchlist", json={"symbol": "VWCE"})

    response = client.patch("/watchlist/VWCE", json={"symbol": "AAPL"})

    assert response.status_code == 422
