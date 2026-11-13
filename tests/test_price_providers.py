from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
import sys

import httpx
import pytest

from prices.providers import (
    InvalidResponseError,
    NbpProvider,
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
        requests_per_minute=0, today=lambda: TODAY, **kwargs,
    )


def csv_quote(day="2026-10-02", close="51.20"):
    return httpx.Response(
        200,
        text=f"Date,Open,High,Low,Close,Volume\n"
        f"{day},50,52,49,{close},1000\n",
    )


def nbp(response=None, calls=None, handler=None, **kwargs):
    def default_handler(request):
        if calls is not None:
            calls.append(request)
        if handler is not None:
            return handler(request)
        return response

    return NbpProvider(
        client=httpx.Client(transport=httpx.MockTransport(default_handler)),
        requests_per_minute=0, today=lambda: TODAY, **kwargs,
    )


def nbp_rate(code="EUR", mid="4.2500", day="2026-10-02"):
    return httpx.Response(200, json={
        "table": "A", "currency": code, "code": code,
        "rates": [{"no": "1/A/NBP/2026", "effectiveDate": day, "mid": mid}],
    })


def nbp_table(rates=None, day="2026-10-02"):
    rates = rates or [
        {"currency": "euro", "code": "EUR", "mid": "4.2500"},
        {"currency": "funt szterling", "code": "GBP", "mid": "5.1000"},
        {"currency": "dolar amerykański", "code": "USD", "mid": "3.9000"},
    ]
    return httpx.Response(200, json=[{
        "table": "A", "no": "1/A/NBP/2026", "effectiveDate": day, "rates": rates,
    }])


def test_twelve_data_quote_forex_infers_currency_when_missing():
    provider = TwelveDataProvider(
        "secret", requests_per_minute=0, today=lambda: TODAY,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={
                "symbol": "EUR/PLN", "close": "4.25",
                "datetime": "2026-10-02",
            })
        )),
    )
    quote = provider.get_daily_quote("EUR/PLN")
    assert quote.currency == "PLN"
    assert quote.price == Decimal("4.25")
    assert quote.source == "twelvedata"


@pytest.mark.parametrize(("symbol", "provider_symbol"), [
    ("PKO.WA", "PKO"), ("PKO", "PKO"), ("PKOBP", "PKO"),
    ("PZU.WA", "PZU"), ("PZU", "PZU"),
])
def test_twelve_data_maps_warsaw_quotes_to_mic(symbol, provider_symbol):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={
            "symbol": provider_symbol, "mic_code": "XWAR", "close": "51.25",
            "currency": "PLN", "datetime": TODAY.isoformat(),
        })

    provider = TwelveDataProvider(
        "test-key", requests_per_minute=0, today=lambda: TODAY,
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )

    quote = provider.get_daily_quote(symbol)

    assert calls[0].url.path == "/quote"
    assert calls[0].url.params["symbol"] == provider_symbol
    assert calls[0].url.params["mic_code"] == "XWAR"
    assert quote.symbol == symbol
    assert quote.price == Decimal("51.25")
    assert quote.currency == "PLN"


def test_twelve_data_rejects_warsaw_quote_with_wrong_mic():
    provider = TwelveDataProvider(
        "test-key", requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={
                "symbol": "PKO", "mic_code": "XNYS", "close": "51.25",
                "currency": "PLN", "datetime": TODAY.isoformat(),
            })
        )),
    )

    with pytest.raises(InvalidResponseError, match="different exchange"):
        provider.get_daily_quote("PKO.WA")


def test_nbp_parses_direct_pln_pair():
    calls = []
    quote = nbp(nbp_rate(), calls).get_daily_quote("EUR/PLN")
    assert quote.symbol == "EUR/PLN"
    assert quote.price == Decimal("4.2500")
    assert quote.currency == "PLN"
    assert quote.source == "nbp"
    assert quote.trading_date == date(2026, 10, 2)
    assert calls[0].url.path.endswith("/rates/a/eur/")
    assert calls[0].headers.get("accept") == "application/json"


def test_nbp_inverts_pln_base_pair():
    quote = nbp(nbp_rate(code="USD", mid="4.0000")).get_daily_quote("PLN/USD")
    assert quote.price == Decimal("0.25")
    assert quote.currency == "USD"


def test_nbp_triangulates_cross_from_same_table():
    calls = []
    quote = nbp(nbp_table(), calls).get_daily_quote("GBP/EUR")
    assert quote.price == Decimal("5.1000") / Decimal("4.2500")
    assert quote.currency == "EUR"
    assert quote.source == "nbp"
    assert calls[0].url.path.endswith("/tables/a/")


def test_nbp_requests_exact_trading_date_and_fails_when_missing():
    calls = []

    def handle(request):
        calls.append(request)
        if "2026-10-04" in str(request.url):
            return httpx.Response(404, text="404 NotFound - Not Found - Brak danych")
        return nbp_rate(day="2026-10-02")

    provider = nbp(handler=handle)
    day = date(2026, 10, 2)
    quote = provider.get_daily_quote("EUR/PLN", trading_date=day)
    assert quote.trading_date == day
    assert "2026-10-02" in str(calls[0].url)
    with pytest.raises(SymbolNotFoundError):
        provider.get_daily_quote("EUR/PLN", trading_date=date(2026, 10, 4))


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (httpx.TimeoutException("secret"), ProviderNetworkError),
        (httpx.ConnectError("secret"), ProviderNetworkError),
    ],
)
def test_nbp_maps_network_errors(error, expected):
    def handle(request):
        raise error

    provider = nbp(handler=handle)
    with pytest.raises(expected) as info:
        provider.get_daily_quote("EUR/PLN")
    assert "secret" not in str(info.value)


def test_nbp_rejects_non_forex_symbols():
    with pytest.raises(SymbolNotFoundError):
        nbp(nbp_rate()).get_daily_quote("AAPL")


def test_twelve_data_historical_quote_requests_exact_day_and_never_uses_latest():
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={
            "meta": {"symbol": "EUR/PLN", "currency_quote": "PLN"},
            "values": [{"datetime": "2026-10-02", "close": "4.25"}],
        })

    provider = TwelveDataProvider(
        "test-key", requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    day = date(2026, 10, 2)
    quote = provider.get_exchange_rate("EUR", "PLN", trading_date=day)
    assert quote.trading_date == day
    assert quote.price == Decimal("4.25")
    assert calls[0].url.path == "/time_series"
    assert dict(calls[0].url.params) == {
        "symbol": "EUR/PLN", "interval": "1day", "adjust": "none",
        "start_date": "2026-10-02", "end_date": "2026-10-02",
    }
    with pytest.raises(PriceProviderError):
        provider.get_daily_quote("EUR/PLN", trading_date=date(2026, 10, 4))


def test_stooq_historical_quote_requests_exact_day():
    calls = []
    day = date(2026, 10, 2)
    quote = stooq(csv_quote(), calls).get_daily_quote("PKO.WA", trading_date=day)
    assert quote.trading_date == day
    assert calls[0].url.params["d1"] == calls[0].url.params["d2"] == "20261002"
    with pytest.raises(PriceProviderError):
        stooq(csv_quote()).get_daily_quote("PKO.WA", trading_date=date(2026, 10, 4))


def test_yahoo_historical_quote_filters_exact_day_and_bounds_request():
    import pandas as pd

    ticker = Mock()
    ticker.history.return_value = pd.DataFrame(
        {"Close": [123, 456]}, index=pd.to_datetime(["2026-10-01", "2026-10-02"]),
    )
    ticker._price_history._history_metadata = {"currency": "USD"}
    provider = YFinanceProvider(ticker_factory=lambda _: ticker, requests_per_minute=0)
    quote = provider.get_daily_quote("AAPL", trading_date=date(2026, 10, 1))
    assert quote.price == Decimal("123")
    assert quote.trading_date == date(2026, 10, 1)
    ticker.history.assert_called_once_with(
        start="2026-10-01", end="2026-10-02", interval="1d",
        auto_adjust=False, timeout=10, raise_errors=True,
    )
    with pytest.raises(PriceProviderError):
        provider.get_daily_quote("AAPL", trading_date=date(2026, 10, 4))


def test_historical_router_falls_back_on_wrong_date_and_passes_date_to_provider():
    twelve = adapter(daily(source="twelvedata"))
    yahoo = adapter(daily(timestamp=datetime(2026, 10, 1)))
    day = date(2026, 10, 1)
    quote = router({"twelvedata": twelve, "yfinance": yahoo}).get_daily_quote(
        "AAPL", trading_date=day,
    )
    assert quote.trading_date == day
    twelve.get_daily_quote.assert_called_once_with("AAPL", trading_date=day)
    yahoo.get_daily_quote.assert_called_once_with("AAPL", trading_date=day)


def test_historical_router_accepts_quotes_older_than_live_freshness_window():
    day = date(2026, 9, 14)  # more than 7 days before TODAY
    quote = router({
        "yfinance": adapter(daily(timestamp=datetime(2026, 9, 14))),
    }).get_daily_quote("AAPL", trading_date=day)
    assert quote.trading_date == day
    with pytest.raises(PriceProviderError, match="No daily quote"):
        router({
            "yfinance": adapter(daily(timestamp=datetime(2026, 9, 14))),
        }).get_daily_quote("AAPL")


@pytest.mark.parametrize(
    ("symbol", "mapped", "currency"),
    [("PKO.WA", "pko", "PLN"), ("vwce.de", "vwce.de", "EUR")],
)
def test_stooq_uses_completed_history_endpoint_and_explicit_mappings(symbol, mapped, currency):
    calls = []
    quote = stooq(csv_quote(), calls, timeout=99).get_daily_quote(symbol)
    assert quote.symbol == symbol.upper()
    assert quote.price == Decimal("51.20")
    assert quote.currency == currency
    assert quote.trading_date == date(2026, 10, 2)
    assert quote.adjusted is None
    assert calls[0].url.host == "stooq.pl"
    assert calls[0].url.path == "/q/d/l/"
    assert dict(calls[0].url.params) == {
        "s": mapped, "i": "d", "d1": "20260904", "d2": "20261005",
    }
    assert calls[0].extensions["timeout"]["read"] == 10


@pytest.mark.parametrize("symbol", [
    "PKO", "VWCE.XX", "AAPL", "EUR/PLN", "VOD.L", "PKO.DE.WA", "VWCE.DE.WA",
])
def test_stooq_never_guesses_mapping_or_currency(symbol):
    calls = []
    with pytest.raises(SymbolNotFoundError):
        stooq(csv_quote(), calls).get_daily_quote(symbol)
    assert not calls


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, text="<html>secret</html>"),
     csv_quote(day="N/D"), csv_quote(close="NaN"), csv_quote(close="-1"),
     csv_quote(day="2026-10-06"), csv_quote(day="20261002")],
)
def test_stooq_rejects_malformed_daily_data(response):
    with pytest.raises(InvalidResponseError):
        stooq(response).get_daily_quote("PKO.WA")


def test_stooq_missing_data_is_unsupported():
    with pytest.raises(SymbolNotFoundError):
        stooq(csv_quote(close="N/D")).get_daily_quote("PKO.WA")


def test_stooq_selects_latest_completed_bar_from_unsorted_history():
    response = httpx.Response(200, text=(
        "Date,Open,High,Low,Close,Volume\n"
        "2026-10-02,50,52,49,51.20,1000\n"
        "2026-10-01,50,51,49,50.10,1000\n"
    ))
    quote = stooq(response).get_daily_quote("PKO.WA")
    assert quote.price == Decimal("51.20")
    assert quote.trading_date == date(2026, 10, 2)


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


def yahoo(entries=None, currency="USD", error=None, metadata=None):
    ticker = Mock()
    ticker.history.return_value = History(
        entries if entries is not None else
        [(datetime(2026, 10, 2), {"Close": "123.45"}),
         (datetime(2026, 10, 5), {"Close": "999"})]
    )
    ticker.history.side_effect = error
    ticker._price_history = SimpleNamespace(_history_metadata=metadata or {"currency": currency})
    provider = YFinanceProvider(
        ticker_factory=Mock(return_value=ticker), today=lambda: TODAY,
        requests_per_minute=0,
    )
    return provider, ticker


def test_yahoo_selects_latest_unadjusted_close_and_metadata_currency():
    provider, ticker = yahoo(currency="EUR")
    quote = provider.get_daily_quote(" vwce.de ")
    assert quote.symbol == "VWCE.DE"
    assert quote.price == Decimal("999")
    assert quote.currency == "EUR"
    assert quote.trading_date == TODAY
    assert quote.adjusted is False
    ticker.history.assert_called_once_with(
        period="1mo", interval="1d", auto_adjust=False, timeout=10, raise_errors=True,
    )
    ticker.get_history_metadata.assert_not_called()


def test_yahoo_uses_exchange_local_index_date():
    provider, _ = yahoo([(datetime(2026, 10, 2, tzinfo=timezone.utc), {"Close": "3"})])
    assert provider.get_daily_quote("AAPL").trading_date == date(2026, 10, 2)


def test_yahoo_includes_today_without_session_close_check():
    provider, _ = yahoo(currency="EUR")
    quote = provider.get_daily_quote("VWCE.DE")
    assert quote.trading_date == TODAY
    assert quote.price == Decimal("999")


@pytest.mark.parametrize("symbol", ["BRK.A", "BRK.B"])
def test_yahoo_share_classes_map_internal_ticker_and_preserve_canonical_symbol(symbol):
    provider, _ = yahoo()
    quote = provider.get_daily_quote(symbol)
    provider._ticker_factory.assert_called_once_with(symbol.replace(".", "-"))
    assert quote.symbol == symbol
    assert router({})._routes(symbol) == ("twelvedata", "yfinance")


@pytest.mark.parametrize("xtb_symbol,yahoo_symbol,currency", [
    ("CAC.FR", "CAC.PA", "EUR"),
    ("100D.UK", "100D.L", "GBP"),
    ("PKN.PL", "PKN.WA", "PLN"),
    ("MSFT.US", "MSFT", "USD"),
    ("X7PS.DE", "X7PS.MI", "EUR"),
])
def test_yahoo_maps_xtb_exchange_suffixes_and_preserves_canonical_symbol(
    xtb_symbol, yahoo_symbol, currency,
):
    provider, _ = yahoo(currency=currency)

    quote = provider.get_daily_quote(xtb_symbol)

    provider._ticker_factory.assert_called_once_with(yahoo_symbol)
    assert quote.symbol == xtb_symbol
    assert router({})._routes(xtb_symbol) == ("yfinance", "stooq")


@pytest.mark.parametrize(("symbol", "yahoo_symbol"), [
    ("PKO", "PKO.WA"), ("PKOBP", "PKO.WA"), ("PZU", "PZU.WA"),
])
def test_yahoo_maps_legacy_warsaw_symbols_and_preserves_symbol(symbol, yahoo_symbol):
    provider, _ = yahoo(currency="PLN")

    quote = provider.get_daily_quote(symbol)

    provider._ticker_factory.assert_called_once_with(yahoo_symbol)
    assert quote.symbol == symbol


def test_yahoo_minor_units_are_converted_not_mislabelled():
    provider, _ = yahoo(
        entries=[(datetime(2026, 10, 2), {"Close": "123.45"})],
        currency="GBp",
    )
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
    [("PKO.WA", ("twelvedata", "yfinance")), ("PZU.WA", ("twelvedata", "yfinance")),
     ("VWCE.DE", ("yfinance", "stooq")),
     ("VOD.L", ("yfinance", "stooq")), ("ETF.PA", ("yfinance", "stooq")),
     ("ETF.AS", ("yfinance", "stooq")), ("ETF.MI", ("yfinance", "stooq")),
     ("AAPL", ("twelvedata", "yfinance")), ("EUR/PLN", ("twelvedata",))],
)
def test_exchange_routes_and_forex_without_nbp(symbol, sources):
    assert router({})._routes(symbol) == sources


@pytest.mark.parametrize(
    ("trading_date", "sources"),
    [(None, ("twelvedata", "nbp")), (date(2026, 10, 2), ("nbp", "twelvedata"))],
)
def test_forex_route_prefers_live_market_or_historical_fixing(trading_date, sources):
    assert router({"nbp": adapter(), "twelvedata": adapter()})._routes(
        "EUR/PLN", trading_date=trading_date,
    ) == sources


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
        {"adjusted": "true"},
        {"adjusted": 0},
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


@pytest.mark.parametrize("adjusted", [True, False, None])
def test_router_preserves_known_or_unknown_adjustment_state(adjusted):
    quote = daily(adjusted=adjusted)
    assert router({"yfinance": adapter(quote)}).get_daily_quote("AAPL").adjusted is adjusted


def test_router_logs_success_to_application_logger(caplog):
    caplog.set_level("INFO", logger="eclipsis.prices.router")
    router({"yfinance": adapter()}).get_daily_quote("AAPL")
    assert "provider=yfinance source=yfinance symbol=AAPL trading_date=2026-10-02" in caplog.text
    assert any(record.name == "eclipsis.prices.router" for record in caplog.records)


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


@pytest.mark.parametrize("retries", [0, 2])
def test_stooq_network_failure_skips_retries_and_cools_down_across_symbols(retries):
    now = [0.0]
    sleeps = []
    primary = adapter(error=ProviderNetworkError("secret"))
    secondary = adapter(daily(symbol="CCC.WA", currency="PLN"))
    routed = router(
        {"stooq": primary, "yfinance": secondary},
        clock=lambda: now[0], sleep=sleeps.append, max_retries=retries,
    )
    routed.get_daily_quote("CCC.WA")
    secondary.get_daily_quote.return_value = daily(symbol="CCC2.WA", currency="PLN")
    routed.get_daily_quote("CCC2.WA")
    assert primary.get_daily_quote.call_count == 1
    assert sleeps == []
    now[0] = 61
    secondary.get_daily_quote.return_value = daily(symbol="CCC3.WA", currency="PLN")
    routed.get_daily_quote("CCC3.WA")
    assert primary.get_daily_quote.call_count == 2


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
    assert primary.get_daily_quote.call_count == 1
    now[0] = 1000000
    routed.get_daily_quote("MSFT")
    assert primary.get_daily_quote.call_count == 2


def test_forex_never_uses_yahoo_fallback_and_checks_quote_currency():
    td = adapter(daily(symbol="EUR/PLN", source="twelvedata", currency="USD"))
    yf = adapter()
    with pytest.raises(PriceProviderError):
        router({"twelvedata": td, "yfinance": yf}).get_exchange_rate("EUR", "PLN")
    yf.get_daily_quote.assert_not_called()


def test_live_forex_tries_twelvedata_then_nbp():
    nbp = adapter(daily(symbol="EUR/PLN", source="nbp", currency="PLN"))
    td = adapter(error=ProviderNetworkError("secret"))
    result = router({"nbp": nbp, "twelvedata": td}, max_retries=0).get_daily_quote("EUR/PLN")
    assert result.source == "nbp"
    td.get_daily_quote.assert_called_once_with("EUR/PLN")
    nbp.get_daily_quote.assert_called_once_with("EUR/PLN")


def test_historical_forex_tries_nbp_then_twelvedata():
    day = date(2026, 10, 2)
    nbp = adapter(error=ProviderNetworkError("secret"))
    td = adapter(daily(symbol="EUR/PLN", source="twelvedata", currency="PLN"))
    result = router({"nbp": nbp, "twelvedata": td}, max_retries=0).get_daily_quote(
        "EUR/PLN", trading_date=day,
    )
    assert result.source == "twelvedata"
    nbp.get_daily_quote.assert_called_once_with("EUR/PLN", trading_date=day)
    td.get_daily_quote.assert_called_once_with("EUR/PLN", trading_date=day)


def test_forex_router_rejects_wrong_quote_currency_from_nbp_and_falls_back():
    day = date(2026, 10, 2)
    nbp = adapter(daily(symbol="EUR/PLN", source="nbp", currency="USD"))
    td = adapter(daily(symbol="EUR/PLN", source="twelvedata", currency="PLN"))
    result = router({"nbp": nbp, "twelvedata": td}).get_daily_quote(
        "EUR/PLN", trading_date=day,
    )
    assert result.source == "twelvedata"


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


@pytest.mark.parametrize("symbol", ["EUR/USD", "AAPL"])
def test_twelve_data_uses_quote_even_when_market_open(symbol):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={
            "symbol": symbol, "close": "999", "currency": "USD",
            "datetime": "2026-10-05", "is_market_open": True,
        })

    provider = TwelveDataProvider(
        "secret", today=lambda: TODAY, requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    quote = provider.get_daily_quote(symbol)
    assert quote.price == Decimal("999")
    assert quote.trading_date == TODAY
    assert quote.currency == "USD"
    assert quote.adjusted is None
    assert [request.url.path for request in calls] == ["/quote"]
    assert all("secret" not in str(request.url) for request in calls)


@pytest.mark.parametrize("returned_symbol", ["MSFT", "", None, 123])
def test_twelve_data_rejects_mismatched_or_invalid_response_symbol(returned_symbol):
    provider = TwelveDataProvider(
        "secret", requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={
                "symbol": returned_symbol, "close": "123.45", "currency": "USD",
                "datetime": "2026-10-02",
            })
        )),
    )
    with pytest.raises(InvalidResponseError):
        provider.get_daily_quote("AAPL")


def test_twelve_data_normalizes_matching_response_symbol():
    provider = TwelveDataProvider(
        "secret", requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={
                "symbol": " aapl ", "close": "123.45", "currency": "USD",
                "datetime": "2026-10-02",
            })
        )),
    )
    assert provider.get_daily_quote("AAPL").symbol == "AAPL"


@pytest.mark.parametrize("message", [
    "This symbol is available starting with the Grow plan. secret",
    "Upgrade your plan for this instrument. secret",
    "The current plan does not provide access. secret",
    "Access denied for this instrument. secret",
])
@pytest.mark.parametrize("http_status", [200, 404])
def test_twelve_data_plan_refusal_404_is_permission_not_unknown_symbol(message, http_status):
    provider = TwelveDataProvider(
        "secret", requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(http_status, json={
                "status": "error", "code": 404, "message": message,
            })
        )),
    )
    with pytest.raises(PermissionDeniedError) as info:
        provider.get_daily_quote("VWCE.DE")
    assert "secret" not in str(info.value)
    assert "plan" not in str(info.value)


@pytest.mark.parametrize(
    ("status", "expected"), [(429, RateLimitError), (503, ProviderNetworkError)],
)
def test_twelve_data_http_status_takes_priority_over_conflicting_payload(status, expected):
    provider = TwelveDataProvider(
        "secret", requests_per_minute=0,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(status, json={
                "status": "error", "code": 404, "message": "Upgrade your plan secret",
            }, headers={"Retry-After": "120"})
        )),
    )
    with pytest.raises(expected) as info:
        provider.get_daily_quote("AAPL")
    assert "secret" not in str(info.value)
    if isinstance(info.value, RateLimitError):
        assert info.value.retry_after == 120


def test_provider_symbol_validation_supports_leading_digits_without_malformed_separators():
    from prices.providers import validate_symbol
    assert validate_symbol("3MINDIA.DE") == "3MINDIA.DE"
    assert validate_symbol("1ETF") == "1ETF"
    with pytest.raises(SymbolNotFoundError):
        validate_symbol("PKO..WA")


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
