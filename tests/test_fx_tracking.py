from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, inspect, select, text

from models import (
    Instrument, PortfolioLedgerEvent, PriceHistory, upgrade_instrument_currencies,
)
from prices.fx import ensure_fx_pairs, instrument_currencies
from prices.providers import PriceProviderError, PriceQuote, SymbolNotFoundError
from prices.service import latest_fx_rate, refresh_prices


class FXProvider:
    def __init__(self, rates=None, quotes=None):
        self.rates = rates or {}
        self.quotes = quotes or {}
        self.fx_calls = []
        self.quote_calls = []

    def _quote(self, symbol, values):
        if symbol not in values:
            raise SymbolNotFoundError(f"Unsupported symbol {symbol}")
        if isinstance(values[symbol], Exception):
            raise values[symbol]
        price, currency = values[symbol]
        return PriceQuote(
            symbol, Decimal(price), currency, datetime(2026, 10, 2), "test",
        )

    def get_daily_quote(self, symbol):
        self.quote_calls.append(symbol)
        return self._quote(symbol, self.quotes)

    def get_exchange_rate(self, source, target):
        pair = f"{source}/{target}"
        self.fx_calls.append(pair)
        return self._quote(pair, self.rates)


def forex_symbols(db):
    return set(db.scalars(
        select(Instrument.symbol).where(Instrument.asset_type == "FOREX"),
    ))


def test_upgrade_is_idempotent_and_preserves_dynamic_legacy_fallback():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE instruments (id INTEGER PRIMARY KEY, symbol VARCHAR(20), "
            "currency VARCHAR(3))"
        ))
        connection.execute(text(
            "INSERT INTO instruments (symbol, currency) VALUES ('LEGACY', 'EUR')"
        ))
    try:
        upgrade_instrument_currencies(engine)
        upgrade_instrument_currencies(engine)
        columns = {column["name"]: column for column in inspect(engine).get_columns("instruments")}
        assert columns["nominal_currency"]["nullable"]
        assert columns["economic_currency"]["nullable"]
        with engine.begin() as connection:
            row = connection.execute(text("SELECT * FROM instruments")).mappings().one()
            assert row["nominal_currency"] is None
            assert row["economic_currency"] is None
            instrument = Instrument(**row)
            assert instrument_currencies(instrument) == ("EUR", "EUR")
            instrument.currency = "GBP"
            assert instrument_currencies(instrument) == ("GBP", "GBP")
    finally:
        engine.dispose()


def test_currency_resolution():
    instrument = Instrument(currency="EUR", nominal_currency="GBP", economic_currency="CHF")
    assert instrument_currencies(instrument, "USD") == ("CHF", "GBP")
    instrument.economic_currency = None
    assert instrument_currencies(instrument) == ("GBP", "GBP")
    assert instrument_currencies(None, "JPY") == ("JPY", "JPY")
    assert instrument_currencies(None) == (None, None)


def test_registration_is_idempotent_network_free_and_transactional(db):
    existing = Instrument(
        symbol="EUR/PLN", name="Existing Euro", asset_type="FOREX",
        currency="PLN", data_source="stooq",
    )
    db.add(existing)
    db.commit()
    assert ensure_fx_pairs(db, [" eur ", "CHF", "CHF", "PLN"]) == ["CHF/PLN"]
    assert ensure_fx_pairs(db, ["EUR", "CHF"]) == []
    assert existing.name == "Existing Euro"
    assert existing.data_source == "stooq"
    assert forex_symbols(db) == {"EUR/PLN", "CHF/PLN"}
    registered = db.scalar(select(Instrument).where(Instrument.symbol == "CHF/PLN"))
    assert registered.currency == "PLN"
    db.rollback()
    assert forex_symbols(db) == {"EUR/PLN"}


def test_create_edit_register_both_currencies_and_clear_overrides(client, db):
    response = client.post("/instruments", json={
        "symbol": "FUND", "name": "Fund", "asset_type": "ETF", "currency": "PLN",
        "nominal_currency": " eur ", "economic_currency": " chf ",
    })
    assert response.status_code == 201
    assert response.json()["nominal_currency"] == "EUR"
    assert response.json()["economic_currency"] == "CHF"
    assert forex_symbols(db) == {"EUR/PLN", "CHF/PLN"}
    response = client.patch("/instruments/FUND", json={
        "nominal_currency": " gbp ", "economic_currency": " jpy ",
    })
    assert response.status_code == 200
    assert forex_symbols(db) == {"EUR/PLN", "CHF/PLN", "GBP/PLN", "JPY/PLN"}
    response = client.patch("/instruments/FUND", json={
        "currency": "CAD", "nominal_currency": None, "economic_currency": None,
    })
    assert response.status_code == 200
    assert response.json()["nominal_currency"] is None
    assert response.json()["economic_currency"] is None
    assert "CAD/PLN" in forex_symbols(db)


def test_legacy_currency_edit_keeps_dynamic_fallback(client, db):
    response = client.post("/instruments", json={
        "symbol": "LEGACY", "name": "Legacy", "asset_type": "STOCK", "currency": "EUR",
    })
    assert response.status_code == 201
    assert response.json()["nominal_currency"] is None
    response = client.patch("/instruments/LEGACY", json={"currency": "CHF"})
    assert response.status_code == 200
    instrument = db.scalar(select(Instrument).where(Instrument.symbol == "LEGACY"))
    assert instrument_currencies(instrument) == ("CHF", "CHF")
    assert forex_symbols(db) == {"EUR/PLN", "CHF/PLN"}


@pytest.mark.parametrize("field", ["nominal_currency", "economic_currency"])
def test_override_validation(client, field):
    payload = {"symbol": "FUND", "name": "Fund", "asset_type": "ETF"}
    assert client.post("/instruments", json={**payload, field: "EURO"}).status_code == 422
    assert client.post("/instruments", json=payload).status_code == 201
    assert client.patch("/instruments/FUND", json={field: "EU"}).status_code == 422


def test_registered_fx_refreshes_without_portfolio_or_watchlist(db):
    ensure_fx_pairs(db, ["CHF"])
    db.commit()
    provider = FXProvider({"CHF/PLN": ("4.5", "PLN")})
    summary = refresh_prices(db, provider, "PLN")
    assert summary.requested == ["CHF/PLN"]
    assert provider.quote_calls == []
    assert provider.fx_calls == ["CHF/PLN"]
    assert summary.failed == []
    stored = db.scalar(select(PriceHistory))
    assert stored.instrument_id is not None
    assert latest_fx_rate(db, "CHF", "PLN") == Decimal("4.5")
    second = refresh_prices(db, provider, "PLN")
    assert second.failed == []
    assert len(list(db.scalars(select(PriceHistory)))) == 1


def test_failed_holding_still_tracks_economic_and_nominal_currencies(db):
    db.add(Instrument(
        symbol="FUND", name="Fund", asset_type="ETF", currency="PLN",
        nominal_currency="GBP", economic_currency="CHF",
    ))
    db.commit()
    provider = FXProvider({
        "GBP/PLN": ("5", "PLN"), "CHF/PLN": ("4.5", "PLN"),
    })
    summary = refresh_prices(db, provider, "PLN", symbols=["FUND"])
    assert [failure.symbol for failure in summary.failed] == ["FUND"]
    assert set(provider.fx_calls) == {"GBP/PLN", "CHF/PLN"}
    assert forex_symbols(db) == {"GBP/PLN", "CHF/PLN"}
    provider.quote_calls.clear()
    summary = refresh_prices(db, provider, "PLN")
    assert summary.failed == []
    assert provider.quote_calls == []


def test_failed_uncatalogued_holding_uses_portfolio_currency(db):
    db.add(PortfolioLedgerEvent(
        event_type="BUY", symbol="UNKNOWN", broker="TEST", account_type="STANDARD",
        quantity=1, unit_price=1, currency="JPY", fx_rate_to_base=Decimal("0.025"),
        occurred_at=datetime(2026, 10, 2),
    ))
    db.commit()
    provider = FXProvider({"JPY/PLN": ("0.025", "PLN")})
    summary = refresh_prices(db, provider, "PLN")
    assert [failure.symbol for failure in summary.failed] == ["UNKNOWN"]
    assert provider.fx_calls == ["JPY/PLN"]
    assert forex_symbols(db) == {"JPY/PLN"}


def test_missing_quote_currency_uses_nominal_override(db):
    db.add(Instrument(
        symbol="FUND", name="Fund", asset_type="ETF", currency="USD",
        nominal_currency="GBP", economic_currency="CHF",
    ))
    db.commit()
    provider = FXProvider(
        {"GBP/PLN": ("5", "PLN"), "CHF/PLN": ("4.5", "PLN")},
        {"FUND": ("100", None)},
    )
    summary = refresh_prices(db, provider, "PLN", symbols=["FUND"])
    assert summary.failed == []
    row = db.scalar(select(PriceHistory).where(PriceHistory.symbol == "FUND"))
    assert row.currency == "GBP"
    assert set(provider.fx_calls) == {"GBP/PLN", "CHF/PLN"}


def test_unsupported_direct_uses_persistent_eur_cross_and_logs_failure(db, caplog):
    ensure_fx_pairs(db, ["CHF"])
    db.commit()
    provider = FXProvider({
        "CHF/EUR": ("1.1", "EUR"), "EUR/PLN": ("4.3", "PLN"),
    })
    summary = refresh_prices(db, provider, "PLN")
    assert provider.fx_calls == ["CHF/PLN", "CHF/EUR", "EUR/PLN"]
    assert provider.quote_calls == []
    assert [failure.symbol for failure in summary.failed] == ["CHF/PLN"]
    assert "Price not refreshed: symbol=CHF/PLN" in caplog.text
    assert forex_symbols(db) == {"CHF/PLN", "CHF/EUR", "EUR/PLN"}
    assert latest_fx_rate(db, "CHF", "PLN") == Decimal("4.73")
    assert latest_fx_rate(db, "PLN", "CHF") == pytest.approx(Decimal(1) / Decimal("4.73"))
    provider.fx_calls.clear()
    refresh_prices(db, provider, "PLN")
    assert len(provider.fx_calls) == len(set(provider.fx_calls)) == 3
    assert all("USD" not in pair for pair in provider.fx_calls)


def test_direct_success_does_not_fetch_or_register_cross_alternatives(db):
    ensure_fx_pairs(db, ["CHF"])
    db.commit()
    provider = FXProvider({"CHF/PLN": ("4.5", "PLN")})
    refresh_prices(db, provider, "PLN")
    assert provider.fx_calls == ["CHF/PLN"]
    assert forex_symbols(db) == {"CHF/PLN"}


def test_router_style_provider_failure_also_tries_eur_cross(db):
    ensure_fx_pairs(db, ["CHF"])
    db.commit()
    provider = FXProvider({
        "CHF/PLN": PriceProviderError("No daily quote for CHF/PLN (permission_denied)"),
        "CHF/EUR": ("1.1", "EUR"), "EUR/PLN": ("4.3", "PLN"),
    })
    summary = refresh_prices(db, provider, "PLN")
    assert [failure.symbol for failure in summary.failed] == ["CHF/PLN"]
    assert latest_fx_rate(db, "CHF", "PLN") == Decimal("4.73")
    assert provider.fx_calls == ["CHF/PLN", "CHF/EUR", "EUR/PLN"]


def test_unsupported_crosses_are_reported_without_usd_intermediate(db):
    ensure_fx_pairs(db, ["JPY"])
    db.commit()
    provider = FXProvider()
    summary = refresh_prices(db, provider, "PLN")
    assert {failure.symbol for failure in summary.failed} == {
        "JPY/PLN", "JPY/EUR", "EUR/PLN",
    }
    assert provider.fx_calls == ["JPY/PLN", "JPY/EUR", "EUR/PLN"]
    assert latest_fx_rate(db, "JPY", "PLN") is None
