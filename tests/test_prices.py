from collections.abc import Callable, Generator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from main import app
from models import (
    Instrument, Log, Portfolio, PortfolioLedgerEvent, PriceHistory, WatchedInstrument,
)
from prices import scheduler as price_scheduler
from scripts.backfill_prices import (
    ledger_weekly_symbols, missing_weekly_quotes, weekly_boundary_dates,
)
from prices.providers import (
    MissingPriceDataError,
    PriceProviderError,
    PriceQuote,
    ProviderConfigurationError,
    ProviderNetworkError,
    RateLimitError,
    SymbolNotFoundError,
    TwelveDataProvider,
)
from prices.router import PriceProviderRouter
from prices.service import (
    RATE_LIMIT_SKIPPED,
    RefreshInProgressError,
    _refresh_lock,
    convert_to_base,
    get_price_provider,
    latest_fx_rate,
    refresh_prices,
    refresh_now,
    refresh_yesterday,
    tracked_symbols,
)


API_KEY = "test-key"


def test_weekly_backfill_dates_cover_start_boundary_and_completed_weeks():
    start, days = weekly_boundary_dates(
        as_of=date(2026, 11, 9), end=date(2026, 11, 8), weeks=20,
    )

    assert start == date(2026, 6, 29)
    assert len(days) == 20
    assert days[0] == date(2026, 6, 26)
    assert days[-1] == date(2026, 11, 6)
    assert all(day.weekday() == 4 for day in days)


def test_ledger_backfill_targets_open_and_recently_traded_assets_and_fx(db):
    period_start = date(2026, 6, 29)
    end = date(2026, 11, 8)
    db.add(Instrument(
        symbol="OPEN", name="Open", asset_type="ETF", currency="EUR",
        nominal_currency="USD", economic_currency="CHF",
    ))
    db.add_all([
        PortfolioLedgerEvent(
            event_type="BUY", symbol="OPEN", broker="XTB", account_type="IKE",
            quantity=1, unit_price=10, currency="EUR", fx_rate_to_base=4,
            occurred_at=datetime(2025, 1, 1),
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="SOLD", broker="XTB", account_type="STANDARD",
            quantity=1, unit_price=10, currency="GBP", fx_rate_to_base=5,
            occurred_at=datetime(2026, 7, 1),
        ),
        PortfolioLedgerEvent(
            event_type="SELL", symbol="SOLD", broker="XTB", account_type="STANDARD",
            quantity=1, unit_price=11, currency="GBP", fx_rate_to_base=5,
            occurred_at=datetime(2026, 7, 2),
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="OLD", broker="XTB", account_type="STANDARD",
            quantity=1, unit_price=10, currency="USD", fx_rate_to_base=4,
            occurred_at=datetime(2025, 1, 1),
        ),
        PortfolioLedgerEvent(
            event_type="SELL", symbol="OLD", broker="XTB", account_type="STANDARD",
            quantity=1, unit_price=11, currency="USD", fx_rate_to_base=4,
            occurred_at=datetime(2025, 2, 1),
        ),
        PortfolioLedgerEvent(
            event_type="DIVIDEND", symbol="DIV", broker="XTB", account_type="STANDARD",
            gross_amount=1, tax_amount=0, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2026, 7, 1),
        ),
    ])
    db.flush()

    assets, fx_pairs = ledger_weekly_symbols(db, period_start, end, "PLN")

    assert assets == ["OPEN", "SOLD"]
    assert fx_pairs == ["CHF/PLN", "EUR/PLN", "GBP/PLN", "USD/PLN"]


def test_weekly_backfill_skips_symbols_with_a_quote_in_boundary_week(db):
    db.add_all([
        PriceHistory(
            symbol="OPEN", price=10, currency="EUR",
            timestamp=datetime(2026, 11, 3), fetched_at=datetime(2026, 11, 3),
            source="test",
        ),
        PriceHistory(
            symbol="EUR/PLN", price=4, currency="PLN",
            timestamp=datetime(2026, 11, 6), fetched_at=datetime(2026, 11, 6),
            source="test",
        ),
    ])
    db.flush()

    missing = missing_weekly_quotes(
        db, ["OPEN", "SOLD", "EUR/PLN"], [date(2026, 11, 6)],
    )

    assert missing == {date(2026, 11, 6): ["SOLD"]}


def quote(symbol: str, close: str, currency: str = "USD", **extra: object) -> dict:
    return {
        "symbol": symbol,
        "name": symbol,
        "exchange": "NASDAQ",
        "currency": currency,
        "datetime": "2026-10-02",
        "timestamp": 1790985600,
        "open": close,
        "close": close,
        "is_market_open": False,
        **extra,
    }


def forex_quote(pair: str, close: str) -> dict:
    base, quote_currency = pair.split("/")
    return {
        "symbol": pair,
        "name": pair,
        "exchange": "Forex",
        "currency_base": base,
        "currency_quote": quote_currency,
        "datetime": "2026-10-02",
        "timestamp": 1790985600,
        "close": close,
    }


def error(code: int, message: str) -> dict:
    return {"code": code, "message": message, "status": "error"}


Responses = dict[str, object]


def make_provider(
    responses: Responses, calls: list[httpx.Request] | None = None, **kwargs: object
) -> TwelveDataProvider:
    """Provider backed by mocked Twelve Data responses keyed by symbol.

    A value is a JSON payload (HTTP 200, like Twelve Data errors), an
    ``httpx.Response`` or an exception to raise."""

    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        symbol = request.url.params["symbol"]
        response = responses.get(symbol, error(404, f"symbol {symbol} not found"))
        if isinstance(response, Exception):
            raise response
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    kwargs.setdefault("requests_per_minute", 0)
    return TwelveDataProvider(API_KEY, client=client, **kwargs)


@pytest.fixture
def use_provider() -> Generator[Callable[[Responses], TwelveDataProvider], None, None]:
    def install(responses: Responses) -> TwelveDataProvider:
        provider = make_provider(responses)
        app.dependency_overrides[get_price_provider] = lambda: provider
        return provider

    yield install
    app.dependency_overrides.pop(get_price_provider, None)


# ============================================================================
# TwelveDataProvider
# ============================================================================


def test_daily_quote_returns_decimal_price_and_utc_date() -> None:
    calls: list[httpx.Request] = []
    provider = make_provider({"AAPL": quote("AAPL", "227.79000")}, calls)

    result = provider.get_daily_quote(" aapl ")

    assert result.symbol == "AAPL"
    assert result.price == Decimal("227.79000")
    assert isinstance(result.price, Decimal)
    assert result.currency == "USD"
    assert result.timestamp == datetime(2026, 10, 2)
    assert result.timestamp.tzinfo is None
    assert result.source == "twelvedata"
    request = calls[0]
    assert request.url.path == "/quote"
    assert request.url.params["interval"] == "1day"
    assert request.headers["Authorization"] == f"apikey {API_KEY}"
    assert API_KEY not in str(request.url)


def test_numeric_close_is_parsed_without_float_rounding() -> None:
    provider = make_provider(
        {"X": httpx.Response(200, text='{"close": 0.1, "datetime": "2026-10-02"}')}
    )

    assert provider.get_daily_quote("X").price == Decimal("0.1")


def test_forex_quote_uses_quote_currency() -> None:
    provider = make_provider({"EUR/PLN": forex_quote("EUR/PLN", "4.2650")})

    rate = provider.get_exchange_rate("eur", "pln")

    assert rate.symbol == "EUR/PLN"
    assert rate.price == Decimal("4.2650")
    assert rate.currency == "PLN"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"datetime": "2026-10-02 15:30:00+02:00"}, datetime(2026, 10, 2, 13, 30)),
        ({"timestamp": 1790985600}, datetime(2026, 10, 3, 0, 0)),
        ({"datetime": "2026-10-02 15:30:00"}, datetime(2026, 10, 2, 15, 30)),
    ],
)
def test_quote_timestamps_are_normalised_to_utc(
    payload: dict, expected: datetime
) -> None:
    provider = make_provider({"X": {"close": "1.5", **payload}})

    assert provider.get_daily_quote("X").timestamp == expected


@pytest.mark.parametrize(
    ("response", "exception"),
    [
        (error(429, "You have run out of API credits"), RateLimitError),
        (httpx.Response(429, text="Too Many Requests"), RateLimitError),
        (error(404, "symbol not found"), SymbolNotFoundError),
        (error(400, "**symbol** parameter is invalid"), SymbolNotFoundError),
        (error(403, "available starting with Grow plan"), SymbolNotFoundError),
        (error(401, "invalid api key"), ProviderConfigurationError),
        (error(500, "internal error"), ProviderNetworkError),
        (error(418, "unexpected"), PriceProviderError),
        (httpx.Response(502, text="<html>Bad Gateway</html>"), ProviderNetworkError),
        (httpx.ConnectError("connection refused"), ProviderNetworkError),
        (httpx.ReadTimeout("timed out"), ProviderNetworkError),
        ({"symbol": "X", "datetime": "2026-10-02"}, MissingPriceDataError),
        ({"close": "", "datetime": "2026-10-02"}, MissingPriceDataError),
        ({"close": "abc", "datetime": "2026-10-02"}, MissingPriceDataError),
        ({"close": "0", "datetime": "2026-10-02"}, MissingPriceDataError),
        ({"close": "NaN", "datetime": "2026-10-02"}, MissingPriceDataError),
        ({"close": "1.0"}, MissingPriceDataError),
    ],
)
def test_provider_errors(response: object, exception: type[Exception]) -> None:
    provider = make_provider({"X": response})

    with pytest.raises(exception):
        provider.get_daily_quote("X")


def test_errors_never_contain_the_api_key() -> None:
    provider = make_provider({"X": httpx.ConnectError("connection refused")})

    with pytest.raises(ProviderNetworkError) as excinfo:
        provider.get_daily_quote("X")

    assert API_KEY not in str(excinfo.value)


def test_requires_api_key() -> None:
    with pytest.raises(ProviderConfigurationError):
        TwelveDataProvider("  ")


def test_requests_are_throttled_to_the_plan_limit() -> None:
    now = [100.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    provider = make_provider(
        {"A": quote("A", "1"), "B": quote("B", "2")},
        requests_per_minute=8,
        sleep=sleep,
        clock=lambda: now[0],
    )

    provider.get_daily_quote("A")
    now[0] += 2.5
    provider.get_daily_quote("B")

    assert sleeps == [pytest.approx(5.0)]


# ============================================================================
# Refresh service
# ============================================================================


def add_tracked(db: Session) -> None:
    db.add_all(
        [
            PortfolioLedgerEvent(
                event_type="BUY", symbol="AAPL", broker="MBANK", account_type="STANDARD",
                quantity=Decimal("2"), unit_price=Decimal("200"), currency="USD",
                fx_rate_to_base=Decimal("4"), occurred_at=datetime(2026, 11, 10),
            ),
            PortfolioLedgerEvent(
                event_type="BUY", symbol="CDR", broker="MBANK", account_type="STANDARD",
                quantity=Decimal("1"), unit_price=Decimal("100"), currency="PLN",
                fx_rate_to_base=Decimal("1"), occurred_at=datetime(2026, 11, 10),
            ),
            WatchedInstrument(symbol="MSFT"),
        ]
    )
    db.commit()


def test_tracked_symbols_include_legacy_positions_missing_from_ledger(db: Session) -> None:
    db.add_all([
        Portfolio(symbol="PKO", quantity=Decimal("10"), avg_purchase_price=Decimal("50"), currency="PLN"),
        Portfolio(symbol="PKOBP", quantity=Decimal("5"), avg_purchase_price=Decimal("50"), currency="PLN"),
        Portfolio(symbol="PZU", quantity=Decimal("20"), avg_purchase_price=Decimal("40"), currency="PLN"),
        Portfolio(symbol="SOLD", quantity=Decimal("5"), avg_purchase_price=Decimal("10"), currency="PLN"),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="OPEN", broker="MBANK", account_type="STANDARD",
            quantity=1, unit_price=10, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2026, 11, 10),
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="SOLD", broker="MBANK", account_type="STANDARD",
            quantity=5, unit_price=10, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2026, 11, 8),
        ),
        PortfolioLedgerEvent(
            event_type="SELL", symbol="SOLD", broker="MBANK", account_type="STANDARD",
            quantity=5, unit_price=11, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2026, 11, 9),
        ),
    ])
    db.commit()

    assert tracked_symbols(db) == ["OPEN", "PKO", "PKOBP", "PZU"]


def test_refresh_routes_legacy_warsaw_symbols_and_preserves_storage_symbols(db: Session) -> None:
    db.add_all([
        Portfolio(symbol="PKOBP", quantity=Decimal("5"), avg_purchase_price=Decimal("50"), currency="PLN"),
        Portfolio(symbol="PZU", quantity=Decimal("20"), avg_purchase_price=Decimal("40"), currency="PLN"),
    ])
    db.flush()
    provider = PriceProviderRouter({
        "twelvedata": make_provider({
            "PKO": quote("PKO", "51.25", "PLN", mic_code="XWAR", datetime=date.today().isoformat()),
            "PZU": quote("PZU", "43.50", "PLN", mic_code="XWAR", datetime=date.today().isoformat()),
        }),
    })

    summary = refresh_prices(db, provider, "PLN")

    assert summary.requested == ["PKOBP", "PZU"]
    assert [item.symbol for item in summary.refreshed] == ["PKOBP", "PZU"]
    assert summary.failed == []
    rows = {row.symbol: row for row in db.scalars(select(PriceHistory))}
    assert set(rows) == {"PKOBP", "PZU"}
    assert all(row.source == "twelvedata" for row in rows.values())


def test_refresh_stores_prices_and_fx_rates(db: Session) -> None:
    add_tracked(db)
    provider = make_provider(
        {
            "AAPL": quote("AAPL", "227.79"),
            "CDR": quote("CDR", "150.5", currency="PLN"),
            "MSFT": quote("MSFT", "430.10"),
            "USD/PLN": forex_quote("USD/PLN", "3.9512"),
        }
    )

    summary = refresh_prices(db, provider, "PLN")

    assert summary.requested == ["AAPL", "CDR", "MSFT"]
    assert [q.symbol for q in summary.refreshed] == ["AAPL", "CDR", "MSFT", "USD/PLN"]
    assert summary.failed == []
    rows = {row.symbol: row for row in db.scalars(select(PriceHistory))}
    assert set(rows) == {"AAPL", "CDR", "MSFT", "USD/PLN"}
    assert Decimal(rows["AAPL"].price) == Decimal("227.79")
    assert rows["AAPL"].currency == "USD"
    assert rows["AAPL"].source == "twelvedata"
    assert rows["AAPL"].timestamp == datetime(2026, 10, 2)
    assert rows["USD/PLN"].currency == "PLN"
    assert latest_fx_rate(db, "USD", "PLN") == Decimal("3.9512")
    assert latest_fx_rate(db, "PLN", "PLN") == Decimal(1)
    assert convert_to_base(Decimal("227.79"), Decimal("3.9512")) == Decimal("900.04")


def test_refresh_is_idempotent_for_the_same_day(db: Session) -> None:
    add_tracked(db)
    responses: Responses = {
        "AAPL": quote("AAPL", "227.79"),
        "CDR": quote("CDR", "150.5", currency="PLN"),
        "MSFT": quote("MSFT", "430.10"),
        "USD/PLN": forex_quote("USD/PLN", "3.9512"),
    }
    refresh_prices(db, make_provider(responses), "PLN")
    responses["AAPL"] = quote("AAPL", "228.00")

    refresh_prices(db, make_provider(responses), "PLN")

    rows = list(db.scalars(select(PriceHistory).where(PriceHistory.symbol == "AAPL")))
    assert len(rows) == 1
    assert Decimal(rows[0].price) == Decimal("228.00")


def test_refresh_now_snapshots_latest_quote_at_request_time(db, monkeypatch):
    request_time = [datetime(2026, 10, 27, 18, 0)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return request_time[0].replace(tzinfo=timezone.utc) if tz else request_time[0]

    class Provider:
        def get_daily_quote(self, symbol):
            return PriceQuote(
                symbol, Decimal("100"), "PLN", datetime(2026, 10, 26), "test",
            )

    monkeypatch.setattr("prices.service.datetime", Clock)
    db.add_all([WatchedInstrument(symbol="AAPL"), WatchedInstrument(symbol="MSFT")])
    db.commit()

    summary = refresh_now(db, Provider())

    rows = list(db.scalars(select(PriceHistory).order_by(PriceHistory.symbol)))
    assert not summary.failed
    assert [row.symbol for row in rows] == ["AAPL", "MSFT"]
    assert all(row.timestamp == datetime(2026, 10, 26) for row in rows)
    assert all(row.fetched_at == request_time[0] for row in rows)
    assert summary.started_at == request_time[0]

    request_time[0] += timedelta(hours=1)
    refresh_now(db, Provider())

    rows = list(db.scalars(select(PriceHistory).order_by(PriceHistory.symbol)))
    assert len(rows) == 2
    assert all(row.fetched_at == request_time[0] for row in rows)


def test_refresh_continues_after_unknown_symbol_and_missing_data(
    db: Session,
) -> None:
    add_tracked(db)
    provider = make_provider(
        {
            "AAPL": error(404, "symbol not found"),
            "CDR": {"symbol": "CDR", "datetime": "2026-10-02"},
            "MSFT": quote("MSFT", "430.10"),
            "USD/PLN": httpx.ConnectError("down"),
        }
    )

    summary = refresh_prices(db, provider, "PLN")

    assert [q.symbol for q in summary.refreshed] == ["MSFT"]
    assert {f.symbol for f in summary.failed} == {"AAPL", "CDR", "USD/PLN"}
    assert [row.symbol for row in db.scalars(select(PriceHistory))] == ["MSFT"]


def test_refresh_stops_on_rate_limit(db: Session) -> None:
    add_tracked(db)
    calls: list[httpx.Request] = []
    provider = make_provider(
        {
            "AAPL": quote("AAPL", "227.79"),
            "CDR": error(429, "You have run out of API credits for the current minute"),
            "MSFT": quote("MSFT", "430.10"),
        },
        calls,
    )

    summary = refresh_prices(db, provider, "PLN")

    assert [q.symbol for q in summary.refreshed] == ["AAPL"]
    failures = {f.symbol: f.reason for f in summary.failed}
    assert "429" in failures["CDR"]
    assert failures["MSFT"] == RATE_LIMIT_SKIPPED
    assert failures["USD/PLN"] == RATE_LIMIT_SKIPPED
    assert [request.url.params["symbol"] for request in calls] == ["AAPL", "CDR"]


def test_refresh_uses_known_currency_when_quote_has_none(db: Session) -> None:
    add_tracked(db)
    db.add(Instrument(symbol="MSFT", name="Microsoft", asset_type="STOCK", currency="EUR"))
    db.commit()
    provider = make_provider(
        {
            "AAPL": quote("AAPL", "1", currency="PLN"),
            "CDR": quote("CDR", "1", currency="PLN"),
            "MSFT": {"close": "430.10", "datetime": "2026-10-02"},
            "EUR/PLN": forex_quote("EUR/PLN", "4.27"),
        }
    )

    summary = refresh_prices(db, provider, "PLN")

    refreshed = {q.symbol: q.currency for q in summary.refreshed}
    assert refreshed == {"AAPL": "PLN", "CDR": "PLN", "MSFT": "EUR", "EUR/PLN": "PLN"}


def test_refresh_rejects_invalid_api_key(db: Session) -> None:
    add_tracked(db)
    provider = make_provider({"AAPL": error(401, "invalid api key")})

    with pytest.raises(ProviderConfigurationError):
        refresh_prices(db, provider, "PLN")


def test_concurrent_refresh_is_rejected(db: Session) -> None:
    with _refresh_lock:
        with pytest.raises(RefreshInProgressError):
            refresh_prices(db, make_provider({}), "PLN")


# ============================================================================
# API endpoints
# ============================================================================


def test_refresh_endpoint_requires_api_key(client: TestClient) -> None:
    response = client.post("/prices/refresh")

    assert response.status_code == 503
    assert "TWELVE_DATA_API_KEY" in response.json()["detail"]


@pytest.mark.parametrize("now,yesterday", [
    (datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc), date(2025, 12, 31)),
    (datetime(2024, 3, 1, tzinfo=timezone.utc), date(2024, 2, 29)),
    (datetime(2026, 10, 25, 0, 1, tzinfo=timezone.utc), date(2026, 10, 24)),
])
def test_refresh_yesterday_uses_cet_calendar_day_and_updates_history(db, monkeypatch, now, yesterday):
    from zoneinfo import ZoneInfo

    warsaw = ZoneInfo("Europe/Warsaw")
    monkeypatch.setattr(
        "prices.service.warsaw_today",
        lambda: now.astimezone(warsaw).date(),
    )
    calls = []
    responses = {
        symbol: {"meta": {"symbol": symbol, "currency": currency}, "values": [{
            "datetime": yesterday.isoformat(), "close": close,
        }]}
        for symbol, currency, close in [("AAPL", "USD", "227.79"), ("USD/PLN", "PLN", "3.95")]
    }
    db.add(WatchedInstrument(symbol="AAPL"))
    db.commit()
    provider = make_provider(responses, calls)

    first = refresh_yesterday(db, provider)
    second = refresh_yesterday(db, provider)

    assert not first.failed and not second.failed
    assert {q.symbol for q in first.refreshed} == {"AAPL", "USD/PLN"}
    assert all(q.trading_date == yesterday for q in first.refreshed)
    assert len(list(db.scalars(select(PriceHistory)))) == 2
    for request in calls:
        assert request.url.path == "/time_series"
        assert request.url.params["start_date"] == yesterday.isoformat()
        assert request.url.params["end_date"] == yesterday.isoformat()


def test_refresh_yesterday_rejects_a_different_trading_day(db, monkeypatch):
    from zoneinfo import ZoneInfo

    now = datetime(2026, 10, 27, tzinfo=timezone.utc)
    monkeypatch.setattr(
        "prices.service.warsaw_today",
        lambda: now.astimezone(ZoneInfo("Europe/Warsaw")).date(),
    )

    class Provider:
        def get_daily_quote(self, symbol, *, trading_date=None):
            return PriceQuote(
                symbol, Decimal("100"), "PLN", datetime(2026, 10, 25), "test",
            )

    db.add(WatchedInstrument(symbol="AAPL"))
    db.commit()

    summary = refresh_yesterday(db, Provider())

    assert summary.refreshed == []
    assert [failure.symbol for failure in summary.failed] == ["AAPL"]
    assert db.scalar(select(PriceHistory)) is None


@pytest.mark.parametrize("path", ["/prices/refresh", "/prices/refresh-yesterday"])
def test_manual_refresh_endpoints_share_configuration_and_lock_errors(client, use_provider, path):
    assert client.post(path).status_code == 503
    use_provider({})
    with _refresh_lock:
        assert client.post(path).status_code == 409


@pytest.mark.parametrize("path,method", [
    ("/prices/refresh", "refresh_now"),
    ("/prices/refresh-yesterday", "refresh_yesterday"),
])
def test_manual_refresh_endpoints_call_correct_service(client, use_provider, monkeypatch, path, method):
    from prices.service import RefreshSummary

    provider = use_provider({})
    calls = []

    def action(db, supplied_provider, base_currency):
        calls.append((supplied_provider, base_currency))
        return RefreshSummary(
            base_currency=base_currency, started_at=datetime(2026, 10, 5),
            finished_at=datetime(2026, 10, 5),
        )

    monkeypatch.setattr(f"routes.prices.{method}", action)
    assert client.post(path).status_code == 200
    assert calls == [(provider, "PLN")]


@pytest.mark.parametrize("values", [
    [],
    [{"datetime": "2000-01-01", "close": "150.50"}],
])
def test_refresh_yesterday_reports_missing_day_without_storing_another_date(client, db, use_provider, values):
    db.add(WatchedInstrument(symbol="CDR"))
    db.commit()
    use_provider({"CDR": {
        "meta": {"symbol": "CDR", "currency": "PLN"}, "values": values,
    }})
    response = client.post("/prices/refresh-yesterday")
    assert response.status_code == 200
    assert response.json()["refreshed"] == []
    assert [item["symbol"] for item in response.json()["failed"]] == ["CDR"]
    assert db.scalar(select(PriceHistory)) is None


def test_refresh_endpoint_and_price_history(
    client: TestClient, db: Session, use_provider: Callable
) -> None:
    add_tracked(db)
    use_provider(
        {
            "AAPL": quote("AAPL", "227.79"),
            "CDR": quote("CDR", "150.5", currency="PLN"),
            "MSFT": error(404, "symbol not found"),
            "USD/PLN": forex_quote("USD/PLN", "3.9512"),
        }
    )

    response = client.post("/prices/refresh")

    assert response.status_code == 200
    body = response.json()
    assert body["base_currency"] == "PLN"
    assert body["requested"] == ["AAPL", "CDR", "MSFT"]
    assert body["refreshed"][0] == {
        "symbol": "AAPL",
        "price": "227.79",
        "currency": "USD",
        "timestamp": "2026-10-02T00:00:00Z",
        "source": "twelvedata",
        "adjusted": None,
    }
    assert body["failed"][0]["symbol"] == "MSFT"
    assert body["finished_at"].endswith("Z")

    client.post("/instruments", json={"symbol": "AAPL", "name": "Apple", "asset_type": "STOCK", "currency": "USD"})
    history = client.get("/instruments/aapl/prices")
    assert history.status_code == 200
    data = history.json()
    assert data["symbol"] == "AAPL"
    assert data["total"] == 1
    assert data["base_currency"] == "PLN"
    assert data["last_updated"].endswith("Z")
    assert data["latest"]["source"] == "twelvedata"
    assert Decimal(data["latest"]["price"]) == Decimal("227.79")
    assert Decimal(data["fx_rate"]) == Decimal("3.9512")
    assert data["latest_price_in_base_currency"] == "900.04"

    forex = client.get("/instruments/USD/PLN/prices")
    assert forex.status_code == 200
    assert forex.json()["symbol"] == "USD/PLN"
    assert forex.json()["latest_price_in_base_currency"] == "3.95"


def test_price_history_for_instrument_without_prices(client: TestClient) -> None:
    client.post(
        "/instruments",
        json={"symbol": "VWCE", "name": "Vanguard", "asset_type": "ETF", "currency": "EUR"},
    )

    response = client.get("/instruments/VWCE/prices")

    assert response.status_code == 200
    assert response.json() == {
        "symbol": "VWCE",
        "base_currency": "PLN",
        "last_updated": None,
        "latest": None,
        "fx_rate": None,
        "latest_price_in_base_currency": None,
        "total": 0,
        "items": [],
    }


def test_price_history_is_newest_first_and_limited(
    client: TestClient, db: Session
) -> None:
    for day in (1, 3, 2):
        db.add(
            PriceHistory(
                symbol="CDR",
                price=Decimal(f"10{day}"),
                currency="PLN",
                timestamp=datetime(2026, 10, day),
                source="twelvedata",
            )
        )
    db.commit()

    response = client.get("/instruments/CDR/prices", params={"limit": 2})

    data = response.json()
    assert data["total"] == 3
    assert [item["timestamp"] for item in data["items"]] == [
        "2026-10-03T00:00:00Z",
        "2026-10-02T00:00:00Z",
    ]
    assert data["latest_price_in_base_currency"] == "103.00"


def test_price_history_unknown_symbol(client: TestClient) -> None:
    assert client.get("/instruments/NOPE/prices").status_code == 404
    assert client.get("/instruments/NOPE/prices", params={"limit": 0}).status_code == 422


def test_instrument_with_price_history_cannot_be_deleted(
    client: TestClient, db: Session
) -> None:
    client.post("/instruments", json={"symbol": "CDR", "name": "CD Projekt", "asset_type": "STOCK"})
    db.add(
        PriceHistory(
            symbol="CDR",
            price=Decimal("150"),
            currency="PLN",
            timestamp=datetime(2026, 10, 2),
            source="twelvedata",
        )
    )
    db.commit()

    assert client.delete("/instruments/CDR").status_code == 409


def test_forex_instrument_crud_with_slash(client: TestClient) -> None:
    created = client.post(
        "/instruments",
        json={"symbol": "eur/usd", "name": "Euro / US Dollar", "asset_type": "forex", "currency": "USD"},
    )

    assert created.status_code == 201
    assert created.json()["asset_type"] == "FOREX"
    assert client.get("/instruments/EUR/USD").json()["symbol"] == "EUR/USD"
    assert client.patch("/instruments/EUR/USD", json={"notes": "x"}).status_code == 200
    assert client.delete("/instruments/EUR/USD").status_code == 204


# ============================================================================
# Symbol validation on POST /instruments
# ============================================================================


def test_create_instrument_verifies_symbol(
    client: TestClient, use_provider: Callable
) -> None:
    use_provider({"AAPL": quote("AAPL", "227.79")})

    created = client.post(
        "/instruments", json={"symbol": "aapl", "name": "Apple", "asset_type": "STOCK"}
    )
    unknown = client.post(
        "/instruments", json={"symbol": "NOPE", "name": "Nope", "asset_type": "STOCK"}
    )

    assert created.status_code == 201
    assert created.json()["currency"] == "USD"  # taken from Twelve Data
    assert unknown.status_code == 422
    assert "not found in Twelve Data" in unknown.json()["detail"]
    assert client.get("/instruments/NOPE").status_code == 404


def test_create_instrument_keeps_explicit_currency(
    client: TestClient, use_provider: Callable
) -> None:
    use_provider({"AAPL": quote("AAPL", "227.79")})

    created = client.post(
        "/instruments",
        json={"symbol": "AAPL", "name": "Apple", "asset_type": "STOCK", "currency": "EUR"},
    )

    assert created.status_code == 201
    assert created.json()["currency"] == "EUR"


@pytest.mark.parametrize(
    "response",
    [
        error(429, "You have run out of API credits"),
        httpx.ConnectError("down"),
        error(401, "invalid api key"),
    ],
)
def test_create_instrument_unverifiable_symbol(
    client: TestClient, use_provider: Callable, response: object
) -> None:
    use_provider({"AAPL": response})

    created = client.post(
        "/instruments", json={"symbol": "AAPL", "name": "Apple", "asset_type": "STOCK"}
    )

    assert created.status_code == 503
    assert client.get("/instruments/AAPL").status_code == 404


def test_create_instrument_symbol_without_price_is_accepted(
    client: TestClient, use_provider: Callable
) -> None:
    use_provider({"NEW": {"symbol": "NEW", "datetime": "2026-10-02"}})

    created = client.post(
        "/instruments", json={"symbol": "NEW", "name": "New", "asset_type": "STOCK"}
    )

    assert created.status_code == 201


@pytest.mark.parametrize(
    "payload",
    [
        {"symbol": "PLN", "name": "Cash", "asset_type": "CASH"},
        {"symbol": "VWCE", "name": "Vanguard", "asset_type": "ETF", "data_source": "stooq"},
    ],
)
def test_create_instrument_skips_verification(
    client: TestClient, use_provider: Callable, payload: dict
) -> None:
    use_provider({})

    assert client.post("/instruments", json=payload).status_code == 201


# ============================================================================
# Scheduler
# ============================================================================


def test_scheduler_runs_daily_at_18_utc() -> None:
    scheduler = price_scheduler.create_scheduler()
    job = scheduler.get_job(price_scheduler.JOB_ID)
    now = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)

    next_run = job.trigger.get_next_fire_time(None, now)

    assert next_run == datetime(2026, 10, 5, 18, 0, tzinfo=timezone.utc)
    assert job.max_instances == 1


def test_scheduler_not_started_without_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRICE_SCHEDULER_ENABLED", "true")
    monkeypatch.setenv("TWELVE_DATA_API_KEY", "")
    assert price_scheduler.start_scheduler() is None

    monkeypatch.setenv("PRICE_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("TWELVE_DATA_API_KEY", API_KEY)
    assert price_scheduler.start_scheduler() is None


def test_scheduler_starts_with_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRICE_SCHEDULER_ENABLED", "true")
    monkeypatch.setenv("TWELVE_DATA_API_KEY", API_KEY)

    scheduler = price_scheduler.start_scheduler()
    try:
        assert scheduler is not None
        assert scheduler.running
        next_run = scheduler.get_job(price_scheduler.JOB_ID).next_run_time
        assert (next_run.hour, next_run.minute) == (18, 0)
        assert next_run.utcoffset().total_seconds() == 0
    finally:
        scheduler.shutdown(wait=False)


def job_logs(db: Session) -> list[Log]:
    db.expire_all()
    return list(
        db.scalars(
            select(Log).where(Log.user_action == price_scheduler.JOB_USER_ACTION)
        )
    )


def test_scheduled_job_logs_summary_to_database(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    add_tracked(db)
    provider = make_provider(
        {
            "AAPL": quote("AAPL", "227.79"),
            "CDR": quote("CDR", "150.5", currency="PLN"),
            "MSFT": error(404, "symbol not found"),
            "USD/PLN": forex_quote("USD/PLN", "3.9512"),
        }
    )

    summary = price_scheduler.run_scheduled_refresh(
        session_factory=session_factory, provider_factory=lambda: provider
    )

    assert summary is not None
    assert len(summary.refreshed) == 3
    logs = job_logs(db)
    assert len(logs) == 1
    assert logs[0].level == "WARNING"
    assert "refreshed=3 failed=1" in logs[0].message
    assert "MSFT" in logs[0].message
    assert logs[0].endpoint == price_scheduler.JOB_ENDPOINT
    assert logs[0].logger_name == "eclipsis.prices.scheduler"


def test_scheduled_job_success_is_logged_as_info(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    provider = make_provider({})

    price_scheduler.run_scheduled_refresh(
        session_factory=session_factory, provider_factory=lambda: provider
    )

    logs = job_logs(db)
    assert [log.level for log in logs] == ["INFO"]
    assert "requested=0 refreshed=0 failed=0" in logs[0].message


@pytest.mark.parametrize(
    ("provider", "level", "text"),
    [
        (None, "WARNING", "TWELVE_DATA_API_KEY is not set"),
        (make_provider({"AAPL": error(401, "invalid api key")}), "ERROR", "401"),
    ],
)
def test_scheduled_job_failures_are_logged(
    db: Session,
    session_factory: sessionmaker[Session],
    provider: TwelveDataProvider | None,
    level: str,
    text: str,
) -> None:
    add_tracked(db)

    result = price_scheduler.run_scheduled_refresh(
        session_factory=session_factory, provider_factory=lambda: provider
    )

    assert result is None
    logs = job_logs(db)
    assert [log.level for log in logs] == [level]
    assert text in logs[0].message


def test_scheduled_job_unexpected_error_is_logged_with_traceback(
    db: Session,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("database exploded")

    monkeypatch.setattr(price_scheduler, "refresh_prices", boom)

    result = price_scheduler.run_scheduled_refresh(
        session_factory=session_factory, provider_factory=lambda: make_provider({})
    )

    assert result is None
    logs = job_logs(db)
    assert logs[0].level == "ERROR"
    assert "database exploded" in logs[0].exception


def test_scheduled_job_skips_when_refresh_running(
    db: Session, session_factory: sessionmaker[Session]
) -> None:
    with _refresh_lock:
        price_scheduler.run_scheduled_refresh(
            session_factory=session_factory, provider_factory=lambda: make_provider({})
        )

    assert "another refresh is running" in job_logs(db)[0].message


def test_scheduled_job_never_raises_when_database_is_down() -> None:
    def broken_session() -> Session:
        raise RuntimeError("database unavailable")

    result = price_scheduler.run_scheduled_refresh(
        session_factory=broken_session, provider_factory=lambda: make_provider({})
    )

    assert result is None
