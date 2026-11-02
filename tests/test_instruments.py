from datetime import datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Column, Integer, MetaData, Table, inspect, select
from sqlalchemy.orm import Session

import models
from models import PriceHistory


INSTRUMENT = {
    "symbol": " vwce ",
    "name": " Vanguard FTSE All-World UCITS ETF ",
    "isin": " ie00bk5bqt80 ",
    "asset_type": "etf",
    "currency": "eur",
    "data_source": "yfinance",
    "notes": "Accumulating",
}


def test_instrument_crud(client: TestClient) -> None:
    created = client.post("/instruments", json=INSTRUMENT)
    assert created.status_code == 201
    body = created.json()
    assert body["symbol"] == "VWCE"
    assert body["name"] == "Vanguard FTSE All-World UCITS ETF"
    assert body["isin"] == "IE00BK5BQT80"
    assert body["asset_type"] == "ETF"
    assert body["currency"] == "EUR"

    listed = client.get("/instruments")
    assert listed.status_code == 200
    assert listed.json()["total"] == 2

    fetched = client.get("/instruments/vwce")
    assert fetched.status_code == 200
    assert fetched.json() == body

    updated = client.patch(
        "/instruments/VWCE", json={"data_source": "stooq", "notes": None}
    )
    assert updated.status_code == 200
    assert updated.json()["data_source"] == "stooq"
    assert updated.json()["notes"] is None
    assert updated.json()["name"] == body["name"]
    assert updated.json()["isin"] == body["isin"]

    deleted = client.delete("/instruments/VWCE")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get("/instruments/VWCE").status_code == 404


def test_list_is_sorted_and_filterable(client: TestClient) -> None:
    client.post(
        "/instruments",
        json={"symbol": "PKO", "name": "PKO BP", "asset_type": "STOCK"},
    )
    client.post(
        "/instruments", json={**INSTRUMENT, "symbol": "CSPX", "isin": None}
    )
    client.post("/instruments", json=INSTRUMENT)

    listed = client.get("/instruments").json()
    assert [item["symbol"] for item in listed["items"]] == ["CSPX", "EUR/PLN", "PKO", "VWCE"]

    etfs = client.get("/instruments", params={"asset_type": "ETF"}).json()
    assert etfs["total"] == 2
    assert {item["symbol"] for item in etfs["items"]} == {"CSPX", "VWCE"}

    assert client.get("/instruments", params={"asset_type": "X"}).status_code == 422


def test_defaults_currency_to_pln(client: TestClient) -> None:
    response = client.post(
        "/instruments",
        json={"symbol": "PKO", "name": "PKO BP", "asset_type": "STOCK"},
    )

    assert response.status_code == 201
    assert response.json()["currency"] == "PLN"
    assert response.json()["isin"] is None


def test_rejects_duplicate_symbol(client: TestClient) -> None:
    assert client.post("/instruments", json=INSTRUMENT).status_code == 201

    duplicate = client.post("/instruments", json={**INSTRUMENT, "isin": None})

    assert duplicate.status_code == 409


def test_rejects_duplicate_isin(client: TestClient) -> None:
    assert client.post("/instruments", json=INSTRUMENT).status_code == 201

    duplicate = client.post("/instruments", json={**INSTRUMENT, "symbol": "VWRA"})
    assert duplicate.status_code == 409

    other = client.post(
        "/instruments",
        json={**INSTRUMENT, "symbol": "VWRA", "isin": "IE00BK5BQT81"},
    )
    assert other.status_code == 201
    conflict = client.patch("/instruments/VWRA", json={"isin": "IE00BK5BQT80"})
    assert conflict.status_code == 409


def test_update_keeps_own_isin(client: TestClient) -> None:
    client.post("/instruments", json=INSTRUMENT)

    response = client.patch("/instruments/VWCE", json={"isin": "IE00BK5BQT80"})

    assert response.status_code == 200


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("symbol", ""),
        ("symbol", "   "),
        ("symbol", "X" * 21),
        ("name", ""),
        ("name", None),
        ("isin", "IE00BK5BQT8"),
        ("isin", "1E00BK5BQT80"),
        ("isin", "IE00BK5BQT8X"),
        ("asset_type", "SHARES"),
        ("asset_type", None),
        ("currency", "EU"),
        ("currency", "E1R"),
        ("currency", 123),
        ("data_source", "x" * 51),
    ],
)
def test_create_validates_instrument(
    client: TestClient, field: str, value: object
) -> None:
    response = client.post("/instruments", json={**INSTRUMENT, field: value})

    assert response.status_code == 422


@pytest.mark.parametrize(
    "payload",
    [
        {"name": None},
        {"asset_type": None},
        {"currency": None},
        {"currency": "EURO"},
        {"symbol": "OTHER"},
        {"unknown": "field"},
    ],
)
def test_update_validates_instrument(
    client: TestClient, payload: dict[str, object]
) -> None:
    client.post("/instruments", json=INSTRUMENT)

    response = client.patch("/instruments/VWCE", json=payload)

    assert response.status_code == 422
    assert client.get("/instruments/VWCE").json()["symbol"] == "VWCE"


@pytest.mark.parametrize("method", ["get", "patch", "delete"])
def test_missing_instrument_returns_not_found(
    client: TestClient, method: str
) -> None:
    kwargs = {"json": {"notes": "x"}} if method == "patch" else {}

    response = getattr(client, method)("/instruments/MISSING", **kwargs)

    assert response.status_code == 404


def test_delete_preserves_price_history(client: TestClient, db: Session) -> None:
    client.post("/instruments", json=INSTRUMENT)
    db.add(
        PriceHistory(
            symbol="VWCE",
            timestamp=datetime(2026, 9, 30),
            price=Decimal("120.50"),
            source="test",
        )
    )
    db.commit()

    response = client.delete("/instruments/VWCE")

    assert response.status_code == 409
    assert "price history" in response.json()["detail"]
    assert client.get("/instruments/VWCE").status_code == 200


@pytest.mark.parametrize("legacy_names", [
    (), ("reports",), ("price_observations",), ("reports", "price_observations"),
])
def test_drop_empty_legacy_tables_is_idempotent_and_preserves_other_data(
    session_factory, monkeypatch, legacy_names,
):
    engine = session_factory.kw["bind"]
    metadata = MetaData()
    for name in legacy_names:
        Table(name, metadata, Column("id", Integer, primary_key=True))
    kept = Table("kept", metadata, Column("id", Integer, primary_key=True))
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(kept.insert().values(id=1))

    try:
        models.drop_unused_legacy_tables(engine)
        models.drop_unused_legacy_tables(engine)
        monkeypatch.setattr(models, "engine", engine)
        models.init_db()
        models.init_db()

        assert not {"reports", "price_observations"} & set(inspect(engine).get_table_names())
        assert not {"reports", "price_observations"} & models.Base.metadata.tables.keys()
        with engine.connect() as connection:
            assert connection.scalar(select(kept.c.id)) == 1
    finally:
        metadata.drop_all(engine)


@pytest.mark.parametrize("populated", ["reports", "price_observations"])
def test_legacy_drop_refuses_data_without_dropping_either_table(session_factory, populated):
    engine = session_factory.kw["bind"]
    metadata = MetaData()
    tables = {
        name: Table(name, metadata, Column("id", Integer, primary_key=True))
        for name in ("reports", "price_observations")
    }
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(tables[populated].insert().values(id=1))

    try:
        with pytest.raises(RuntimeError, match=f"non-empty legacy table: {populated}"):
            models.drop_unused_legacy_tables(engine)

        assert set(tables) <= set(inspect(engine).get_table_names())
        with engine.connect() as connection:
            assert connection.scalar(select(tables[populated].c.id)) == 1
    finally:
        metadata.drop_all(engine)
