from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
import sys

import httpx
import pytest

from prices.providers import (
    InvalidResponseError,
    PermissionDeniedError,
    PriceProviderError,
    PriceQuote,
    ProviderConfigurationError,
    ProviderNetworkError,
    RateLimitError,
    RequestThrottle,
    StooqProvider,
    SymbolNotFoundError,
    TwelveDataProvider,
    YFinanceProvider,
    parse_retry_after,
)
from prices.router import PriceProviderRouter


TODAY = date(2026, 10, 5)  # Monday; the latest Friday close is still valid.


def daily(symbol="AAPL", source="yfinance", **overrides):
    values = dict(
        symbol=symbol, source=source, price=Decimal("123.45"), currency="USD",
        timestamp=datetime(2026, 10, 2), adjusted=False,
    )
    values.update(overrides)
    return PriceQuote(**values)


def adapter(quote=None, error=None):
    provider = Mock()
    provider.get_daily_quote.return_value = quote or daily()
    provider.get_daily_quote.side_effect = error
    return provider


def router(providers, **kwargs):
    return PriceProviderRouter(providers, today=lambda: TODAY, **kwargs)


def stooq(response, calls=None, **kwargs):
    def handler(request):
        if calls is not None:
            calls.append(request)
        return response
    return StooqProvider(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        requests_per_minute=0, **kwargs,
    )


def csv_quote(symbol="PKO", day="2026-10-02", close="51.20"):
    return httpx.Response(
        200,
        text=f"Symbol,Date,Time,Open,High,Low,Close,Volume\n"
        f"{symbol},{day},17:00:00,50,52,49,{close},1000\n",
    )


@pytest.mark.parametrize(
    ("symbol", "mapped", "currency"),
    [("PKO.WA", "pko", "PLN"), ("vwce.de", "vwce.de", "EUR")],
)
def test_stooq_uses_structured_latest_endpoint_and_explicit_mappings(symbol, mapped, currency):
    calls = []
    quote = stooq(csv_quote(mapped.upper()), calls, timeout=99).get_daily_quote(symbol)
    assert quote.symbol == symbol.upper()
    assert quote.price == Decimal("51.20")
    assert quote.currency == currency
    assert quote.trading_date == date(2026, 10, 2)
    assert quote.adjusted is None
    assert calls[0].url.host == "stooq.pl"
    assert calls[0].url.path == "/q/l/"
    assert dict(calls[0].url.params) == {
        "s": mapped, "f": "sd2t2ohlcv", "h": "", "e": "csv",
    }
    assert calls[0].extensions["timeout"]["read"] == 10


@pytest.mark.parametrize("symbol", ["PKO", "VWCE.XX", "AAPL", "EUR/PLN", "VOD.L"])
def test_stooq_never_guesses_mapping_or_currency(symbol):
    calls = []
    with pytest.raises(SymbolNotFoundError):
        stooq(csv_quote(), calls).get_daily_quote(symbol)
    assert not calls


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, text="<html>secret</html>"),
     csv_quote(day="N/D"), csv_quote(close="NaN"), csv_quote(close="-1"),
     csv_quote(symbol="OTHER"), csv_quote(day="20261002")],
)
def test_stooq_rejects_malformed_daily_data(response):
    with pytest.raises(InvalidResponseError):
        stooq(response).get_daily_quote("PKO.WA")


def test_stooq_missing_data_is_unsupported():
    with pytest.raises(SymbolNotFoundError):
        stooq(csv_quote(close="N/D")).get_daily_quote("PKO.WA")


@pytest.mark.parametrize(
    ("status", "error"),
    [(403, PermissionDeniedError), (404, SymbolNotFoundError),
     (429, RateLimitError), (503, ProviderNetworkError)],
)
def test_stooq_classifies_errors_without_echoing_body(status, error):
    with pytest.raises(error) as info:
        stooq(httpx.Response(status, text="secret api key")).get_daily_quote("PKO.WA")
    assert "secret" not in str(info.value)


class History:
    def __init__(self, entries):
        self.entries = entries
        self.empty = not entries

    def iterrows(self):
        return iter(self.entries)


def yahoo(entries=None, currency="USD", error=None):
    ticker = Mock()
    ticker.history.return_value = History(
        entries if entries is not None else
        [(datetime(2026, 10, 2), {"Close": "123.45"}),
         (datetime(2026, 10, 5), {"Close": "999"})]
    )
    ticker.history.side_effect = error
    ticker._price_history = SimpleNamespace(_history_metadata={"currency": currency})
    provider = YFinanceProvider(
        ticker_factory=Mock(return_value=ticker), today=lambda: TODAY,
        requests_per_minute=0,
    )
    return provider, ticker


def test_yahoo_selects_latest_completed_unadjusted_close_and_metadata_currency():
    provider, ticker = yahoo(currency="EUR")
    quote = provider.get_daily_quote(" vwce.de ")
    assert quote.symbol == "VWCE.DE"
    assert quote.price == Decimal("123.45")
    assert quote.currency == "EUR"
    assert quote.trading_date == date(2026, 10, 2)
    assert quote.adjusted is False
    ticker.history.assert_called_once_with(
        period="1mo", interval="1d", auto_adjust=False, timeout=10, raise_errors=True,
    )
    ticker.get_history_metadata.assert_not_called()


def test_yahoo_uses_exchange_local_index_date():
    provider, _ = yahoo([(datetime(2026, 10, 2, tzinfo=timezone.utc), {"Close": "3"})])
    assert provider.get_daily_quote("AAPL").trading_date == date(2026, 10, 2)


def test_yahoo_minor_units_are_converted_not_mislabelled():
    provider, _ = yahoo(currency="GBp")
    result = provider.get_daily_quote("VOD.L")
    assert result.currency == "GBP"
    assert result.price == Decimal("1.2345")


@pytest.mark.parametrize("currency", [None, "XYZ", "", "EUR secret", 123])
def test_yahoo_rejects_missing_or_invalid_currency(currency):
    provider, _ = yahoo(currency=currency)
    with pytest.raises(InvalidResponseError):
        provider.get_daily_quote("AAPL")


def test_yahoo_does_not_fetch_implicit_metadata_requests():
    provider, ticker = yahoo()
    ticker._price_history = None
    with pytest.raises(InvalidResponseError):
        provider.get_daily_quote("AAPL")
    ticker.get_history_metadata.assert_not_called()


def test_yahoo_caps_every_actual_library_request_and_closes_owned_session(monkeypatch):
    calls = []

    class Session:
        def __init__(self, **kwargs):
            self.closed = False

        def request(self, *args, **kwargs):
            calls.append(kwargs)

        def close(self):
            self.closed = True

    factory = Mock()
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(Ticker=factory))
    monkeypatch.setitem(sys.modules, "curl_cffi", SimpleNamespace(
        requests=SimpleNamespace(Session=Session),
    ))
    provider = YFinanceProvider(requests_per_minute=0)
    provider._ticker("AAPL")
    session = factory.call_args.kwargs["session"]
    session.request("GET", "https://example.com", timeout=30)
    session.request("GET", "https://example.com", timeout=None)
    assert [call["timeout"] for call in calls] == [10, 10]
    provider.close()
    assert session.closed


@pytest.mark.parametrize(
    ("name", "expected"),
    [("YFRateLimitError", RateLimitError), ("YFPricesMissingError", SymbolNotFoundError),
     ("YFTzMissingError", SymbolNotFoundError), ("Timeout", ProviderNetworkError)],
)
def test_yahoo_classifies_library_errors_and_sanitizes(name, expected):
    exception = type(name, (Exception,), {})("secret")
    provider, _ = yahoo(error=exception)
    with pytest.raises(expected) as info:
        provider.get_daily_quote("AAPL")
    assert "secret" not in str(info.value)
    assert info.value.__suppress_context__


@pytest.mark.parametrize(
    ("symbol", "sources"),
    [("PKO.WA", ("stooq", "yfinance")), ("VWCE.DE", ("yfinance", "stooq")),
     ("VOD.L", ("yfinance", "stooq")), ("ETF.PA", ("yfinance", "stooq")),
     ("ETF.AS", ("yfinance", "stooq")), ("ETF.MI", ("yfinance", "stooq")),
     ("AAPL", ("twelvedata", "yfinance")), ("EUR/PLN", ("twelvedata",))],
)
def test_exchange_routes_and_forex_only_twelve_data(symbol, sources):
    assert router({})._routes(symbol) == sources


@pytest.mark.parametrize("symbol", [
    "AAPL.XX", "A?PL", "X" * 21, "ABC/XYZ", "", "USD/EUR/PLN", "PKO..WA", "AAPL.",
])
def test_invalid_or_unknown_exchange_does_not_call_providers(symbol):
    provider = adapter()
    with pytest.raises(SymbolNotFoundError):
        router({"twelvedata": provider, "yfinance": provider}).get_daily_quote(symbol)
    provider.get_daily_quote.assert_not_called()


@pytest.mark.parametrize(
    "invalid",
    [
        {"timestamp": datetime(2026, 9, 27)},
        {"timestamp": datetime(2026, 10, 6)},
        {"timestamp": None},
        {"price": Decimal("NaN")},
        {"price": Decimal("0")},
        {"price": 123.45},
        {"currency": None},
        {"currency": "XYZ"},
        {"symbol": "OTHER"},
        {"source": "wrong"},
        {"adjusted": True},
    ],
)
def test_router_rejects_bad_quotes_and_falls_back_without_retry(invalid):
    primary = adapter(daily(source="twelvedata", **{k: v for k, v in invalid.items() if k != "source"}))
    if "source" in invalid:
        primary = adapter(daily(source=invalid["source"]))
    fallback = adapter()
    result = router({"twelvedata": primary, "yfinance": fallback}).get_daily_quote("aapl")
    assert result == daily()
    primary.get_daily_quote.assert_called_once_with("AAPL")
    fallback.get_daily_quote.assert_called_once_with("AAPL")


def test_weekend_and_seven_calendar_day_tolerance():
    for day in (date(2026, 10, 2), date(2026, 9, 28)):
        quote = daily(timestamp=datetime.combine(day, datetime.min.time()))
        assert router({"yfinance": adapter(quote)}).get_daily_quote("AAPL") == quote


def test_network_retries_are_bounded_and_backoff_is_injected():
    sleeps = []
    primary = adapter(error=ProviderNetworkError("secret"))
    fallback = adapter()
    result = router(
        {"twelvedata": primary, "yfinance": fallback}, max_retries=99,
        sleep=sleeps.append,
    ).get_daily_quote("AAPL")
    assert result == daily()
    assert primary.get_daily_quote.call_count == 3
    assert sleeps == [1, 2]


def test_transient_retry_can_succeed():
    provider = adapter()
    provider.get_daily_quote.side_effect = [ProviderNetworkError("secret"), daily(source="twelvedata")]
    sleeps = []
    result = router({"twelvedata": provider}, sleep=sleeps.append).get_daily_quote("AAPL")
    assert result.source == "twelvedata"
    assert sleeps == [1]


@pytest.mark.parametrize(
    "error", [PermissionDeniedError("secret"), SymbolNotFoundError("secret"),
              InvalidResponseError("secret"), ProviderConfigurationError("secret")],
)
def test_nontransient_errors_skip_without_retry_and_logs_are_safe(error, caplog):
    primary = adapter(error=error)
    router({"twelvedata": primary, "yfinance": adapter()}).get_daily_quote("AAPL")
    assert primary.get_daily_quote.call_count == 1
    assert "secret" not in caplog.text
    assert "provider=twelvedata symbol=AAPL reason=" in caplog.text


def test_retry_limit_can_be_disabled():
    primary = adapter(error=ProviderNetworkError("secret"))
    router({"twelvedata": primary, "yfinance": adapter()}, max_retries=0).get_daily_quote("AAPL")
    assert primary.get_daily_quote.call_count == 1


def test_rate_limit_cools_down_source_across_symbols_without_sleeping():
    now = [0.0]
    primary = adapter(error=RateLimitError("secret", retry_after=999999))
    secondary = adapter()
    sleeps = []
    routed = router(
        {"twelvedata": primary, "yfinance": secondary},
        clock=lambda: now[0], sleep=sleeps.append,
    )
    routed.get_daily_quote("AAPL")
    secondary.get_daily_quote.return_value = daily(symbol="MSFT")
    routed.get_daily_quote("MSFT")
    assert primary.get_daily_quote.call_count == 1
    assert sleeps == []
    now[0] = 301
    routed.get_daily_quote("MSFT")
    assert primary.get_daily_quote.call_count == 2


def test_forex_never_uses_yahoo_fallback_and_checks_quote_currency():
    td = adapter(daily(symbol="EUR/PLN", source="twelvedata", currency="USD"))
    yf = adapter()
    with pytest.raises(PriceProviderError):
        router({"twelvedata": td, "yfinance": yf}).get_exchange_rate("EUR", "PLN")
    yf.get_daily_quote.assert_not_called()


@pytest.mark.parametrize("all_unsupported", [True, False])
def test_aggregate_classification(all_unsupported):
    error = SymbolNotFoundError if all_unsupported else PermissionDeniedError
    with pytest.raises(PriceProviderError) as info:
        router({
            "twelvedata": adapter(error=error("secret")),
            "yfinance": adapter(error=SymbolNotFoundError("secret")),
        }).get_daily_quote("AAPL")
    assert isinstance(info.value, SymbolNotFoundError) is all_unsupported
    assert "secret" not in str(info.value)


@pytest.mark.parametrize("error", [SymbolNotFoundError, ProviderNetworkError, RateLimitError])
def test_missing_provider_does_not_hide_operational_failure_as_unsupported(error):
    with pytest.raises(PriceProviderError) as info:
        router({"yfinance": adapter(error=error("secret"))}, max_retries=0).get_daily_quote("AAPL")
    assert not isinstance(info.value, SymbolNotFoundError)


def test_router_closes_adapters():
    td, yf = adapter(), adapter()
    router({"twelvedata": td, "yfinance": yf}).close()
    td.close.assert_called_once()
    yf.close.assert_called_once()


@pytest.mark.parametrize(
    ("header", "expected"), [("120", 120), ("-2", 0), ("bad", None), ("NaN", None)],
)
def test_retry_after_seconds(header, expected):
    assert parse_retry_after(header) == expected


def test_retry_after_http_date():
    assert parse_retry_after(
        "Mon, 05 Oct 2026 12:01:00 GMT",
        now=datetime(2026, 10, 5, 12, tzinfo=timezone.utc),
    ) == 60


def test_twelve_data_parses_rate_limit_header_and_masks_error_text():
    provider = TwelveDataProvider(
        "secret", requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(
                429, json={"status": "error", "message": "secret"},
                headers={"Retry-After": "75"},
            )
        )),
    )
    with pytest.raises(RateLimitError) as info:
        provider.get_daily_quote("AAPL")
    assert info.value.retry_after == 75
    assert "secret" not in str(info.value)


@pytest.mark.parametrize("status", [200, 403, 401, 500])
def test_twelve_data_error_payloads_never_echo_server_secrets(status):
    provider = TwelveDataProvider(
        "secret", requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(status, json={
                "status": "error", "code": "403", "message": "secret",
            })
        )),
    )
    with pytest.raises(PriceProviderError) as info:
        provider.get_daily_quote("AAPL")
    assert "secret" not in str(info.value)


def test_shared_injectable_throttle_and_actual_http_timeout():
    now = [100.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    throttle = RequestThrottle(30, clock=lambda: now[0], sleep=sleep)
    calls = []
    first = stooq(csv_quote(), calls, throttle=throttle)
    second = stooq(csv_quote(), calls, throttle=throttle)
    first.get_daily_quote("PKO.WA")
    second.get_daily_quote("PKO.WA")
    assert sleeps == [2]
    assert calls[0].extensions["timeout"]["read"] <= 10


def test_quote_backwards_compatible_default_adjustment():
    quote = PriceQuote("AAPL", Decimal("1"), "USD", datetime(2026, 10, 2), "twelvedata")
    assert quote.adjusted is None
    assert quote.trading_date == date(2026, 10, 2)
