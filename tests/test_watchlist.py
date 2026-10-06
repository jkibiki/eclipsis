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
