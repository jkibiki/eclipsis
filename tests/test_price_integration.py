from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select, text

from main import app
from models import Instrument, Log, Portfolio, PriceHistory, upgrade_price_history
from prices.providers import PriceQuote, ProviderNetworkError, SymbolNotFoundError
from prices.router import PriceProviderRouter
from prices.scheduler import run_startup_refresh
from prices.service import close_price_provider, get_price_provider, store_quote


def test_audit_fields_and_instrument_link_are_exposed(client, db):
    instrument = Instrument(symbol="VWCE.DE", name="Vanguard", asset_type="ETF", currency="EUR")
    db.add(instrument)
    db.commit()
    quote = PriceQuote("VWCE.DE", Decimal("130.12345678"), "EUR", datetime(2026, 10, 2), "yfinance", adjusted=False)
    row = store_quote(db, quote, "EUR")
    db.commit()

    response = client.get("/instruments/VWCE.DE/prices").json()
    latest = response["latest"]
    assert latest["price"] == "130.12345678"
    assert latest["trading_date"] == "2026-10-02"
    assert latest["instrument_id"] == instrument.id
    assert latest["adjusted"] is False
    assert latest["retrieved_at"] == latest["fetched_at"] == response["last_updated"]
    assert row.trading_date == date(2026, 10, 2)


def test_legacy_price_history_upgrade_is_idempotent():
    engine = create_engine("sqlite://")
    Instrument.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE price_history (id INTEGER PRIMARY KEY, symbol VARCHAR(20), "
            "price NUMERIC(24,8), currency VARCHAR(3), timestamp DATETIME, source VARCHAR(50), fetched_at DATETIME)"
        ))
        connection.execute(text(
            "INSERT INTO instruments (id, symbol, name, asset_type) VALUES (1, 'AAPL', 'Apple', 'STOCK')"
        ))
        connection.execute(text(
            "INSERT INTO price_history (symbol, price, timestamp, source, fetched_at) "
            "VALUES ('AAPL', 100.25, '2026-10-02 00:00:00', 'twelvedata', '2026-10-05 11:00:00')"
        ))

    upgrade_price_history(engine)
    upgrade_price_history(engine)

    with engine.connect() as connection:
        row = connection.execute(text("SELECT * FROM price_history")).mappings().one()
        assert row["price"] == 100.25
        assert row["trading_date"] == "2026-10-02"
        assert row["instrument_id"] == 1
        assert row["adjusted"] is None
    engine.dispose()


def test_startup_recovers_missing_prices_and_logs(db, session_factory):
    db.add(Portfolio(symbol="AAPL", quantity=1, avg_purchase_price=100, currency="PLN"))
    db.commit()

    class Provider:
        def get_daily_quote(self, symbol):
            return PriceQuote(symbol, Decimal("101"), "PLN", datetime(2026, 10, 2), "test")

    result = run_startup_refresh(
        session_factory, lambda: Provider(), datetime(2026, 10, 5, 11, tzinfo=timezone.utc)
    )

    assert [quote.symbol for quote in result.refreshed] == ["AAPL"]
    assert db.scalar(select(PriceHistory.symbol)) == "AAPL"
    assert any("missed run" in row.message for row in db.scalars(select(Log)))


def test_startup_does_not_refresh_since_latest_scheduled_run(db, session_factory):
    db.add(Portfolio(symbol="AAPL", quantity=1, avg_purchase_price=100, currency="PLN"))
    db.add(PriceHistory(
        symbol="AAPL", price=100, currency="PLN", timestamp=datetime(2026, 10, 2),
        source="test", fetched_at=datetime(2026, 10, 4, 19),
    ))
    db.commit()

    def unexpected_provider():
        pytest.fail("Fresh prices should not be downloaded on startup")

    assert run_startup_refresh(
        session_factory, unexpected_provider, datetime(2026, 10, 5, 11, tzinfo=timezone.utc)
    ) is None


@pytest.mark.parametrize(
    ("trading_day", "retrieved"),
    [
        (datetime(2026, 10, 2), datetime(2026, 10, 3, 19)),
        (datetime(2026, 9, 1), datetime(2026, 10, 4, 19)),
    ],
)
def test_startup_recovers_missed_run_or_stale_trading_day(db, session_factory, trading_day, retrieved):
    db.add(Portfolio(symbol="AAPL", quantity=1, avg_purchase_price=100, currency="PLN"))
    db.add(PriceHistory(
        symbol="AAPL", price=100, currency="PLN", timestamp=trading_day,
        source="test", fetched_at=retrieved,
    ))
    db.commit()

    class Provider:
        def get_daily_quote(self, symbol):
            return PriceQuote(symbol, Decimal("101"), "PLN", datetime(2026, 10, 2), "test")

    result = run_startup_refresh(
        session_factory, lambda: Provider(), datetime(2026, 10, 5, 11, tzinfo=timezone.utc)
    )
    assert [quote.symbol for quote in result.refreshed] == ["AAPL"]


def test_no_key_still_enables_free_providers(monkeypatch):
    close_price_provider()
    monkeypatch.setenv("YFINANCE_ENABLED", "true")
    monkeypatch.setenv("STOOQ_ENABLED", "true")
    try:
        assert get_price_provider() is not None
    finally:
        close_price_provider()


@pytest.mark.parametrize("symbol", ["AAPL&apikey=bad", "AAPL\nX", "../AAPL", "AAPL..DE", "AAPL."])
def test_invalid_symbol_is_rejected_before_storage(client, symbol):
    response = client.post("/instruments", json={
        "symbol": symbol, "name": "Invalid", "asset_type": "STOCK",
    })
    assert response.status_code == 422


def test_existing_history_links_when_instrument_is_added(client, db):
    store_quote(db, PriceQuote("AAPL", Decimal("100"), "USD", datetime(2026, 10, 2), "test"), "USD")
    db.commit()
    created = client.post("/instruments", json={
        "symbol": "AAPL", "name": "Apple", "asset_type": "STOCK", "currency": "USD",
    })
    assert created.status_code == 201
    db.expire_all()
    assert db.scalar(select(PriceHistory.instrument_id)) == created.json()["id"]


def test_api_refresh_persists_fallback_source(client, db):
    db.add(Portfolio(symbol="PKO.WA", quantity=1, avg_purchase_price=100, currency="PLN"))
    db.commit()

    class Stooq:
        def get_daily_quote(self, symbol):
            raise ProviderNetworkError("network unavailable")

    class Yahoo:
        def get_daily_quote(self, symbol):
            return PriceQuote(symbol, Decimal("60.42"), "PLN", datetime(2026, 10, 2), "yfinance", adjusted=False)

    router = PriceProviderRouter(
        {"stooq": Stooq(), "yfinance": Yahoo()}, max_retries=0,
        today=lambda: date(2026, 10, 5),
    )
    app.dependency_overrides[get_price_provider] = lambda: router
    result = client.post("/prices/refresh").json()
    assert result["failed"] == []
    assert result["refreshed"][0]["source"] == "yfinance"
    history = client.get("/instruments/PKO.WA/prices").json()
    assert history["latest"]["source"] == "yfinance"
    assert history["latest"]["adjusted"] is False


def test_instrument_data_source_cannot_bypass_router_validation(client):
    class Unsupported:
        def get_daily_quote(self, symbol):
            raise SymbolNotFoundError("unknown symbol")

    router = PriceProviderRouter({"stooq": Unsupported(), "yfinance": Unsupported()})
    app.dependency_overrides[get_price_provider] = lambda: router
    created = client.post("/instruments", json={
        "symbol": "UNKNOWN.WA", "name": "Unknown", "asset_type": "STOCK",
        "data_source": "stooq",
    })
    assert created.status_code == 422
    assert client.get("/instruments/UNKNOWN.WA").status_code == 404


def test_failed_refresh_does_not_advance_last_updated(client, db):
    db.add(Portfolio(symbol="PKO.WA", quantity=1, avg_purchase_price=100, currency="PLN"))
    db.add(PriceHistory(
        symbol="PKO.WA", price=60, currency="PLN", timestamp=datetime(2026, 9, 1),
        source="stooq", fetched_at=datetime(2026, 9, 2),
    ))
    db.commit()

    class Stale:
        def get_daily_quote(self, symbol):
            return PriceQuote(symbol, Decimal("60"), "PLN", datetime(2026, 9, 1), "stooq")

    router = PriceProviderRouter({"stooq": Stale()}, today=lambda: date(2026, 10, 5))
    app.dependency_overrides[get_price_provider] = lambda: router
    result = client.post("/prices/refresh").json()
    assert result["refreshed"] == []
    assert result["failed"][0]["symbol"] == "PKO.WA"
    history = client.get("/instruments/PKO.WA/prices").json()
    assert history["last_updated"] == "2026-09-02T00:00:00Z"
