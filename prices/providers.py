"""Twelve Data, NBP, Yahoo and Stooq daily price adapters.

Prices use Decimal and historical bars use naive midnight datetimes. Twelve
Data retains its /quote interface and unknown adjustment status. NBP table A
mid rates are the primary forex source. Yahoo uses unadjusted historical
closes; Stooq historical adjustment status is unknown.
"""

import csv
import io
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any
import httpx


TWELVE_DATA_BASE_URL = "https://api.twelvedata.com"
TWELVE_DATA_SOURCE = "twelvedata"
TWELVE_DATA_SYMBOLS = {
    "PKO": ("PKO", "XWAR"),
    "PKOBP": ("PKO", "XWAR"),
    "PKO.WA": ("PKO", "XWAR"),
    "PZU": ("PZU", "XWAR"),
    "PZU.WA": ("PZU", "XWAR"),
}
# Free ("Basic") plan: 8 API credits per minute, 800 per day.
TWELVE_DATA_FREE_REQUESTS_PER_MINUTE = 8


class PriceProviderError(Exception):
    """Base class for price provider errors."""


class ProviderConfigurationError(PriceProviderError):
    """The provider is not configured or rejected the API key."""


class RateLimitError(PriceProviderError):
    """The provider's rate limit (per minute or per day) was exceeded."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class SymbolNotFoundError(PriceProviderError):
    """The symbol is unknown to the provider or not available on the plan."""

class PermissionDeniedError(SymbolNotFoundError):
    """The provider's plan does not permit this request."""


def _plan_denied(message: str) -> bool:
    text = message.lower()
    if any(phrase in text for phrase in ("access denied", "access restricted", "permission denied")):
        return True
    return bool(
        re.search(r"\bplan\b", text)
        and re.search(r"\b(?:available|access|upgrade|subscription|premium|paid|requires?|restricted)\b", text)
    )


class ProviderNetworkError(PriceProviderError):
    """The provider could not be reached or returned an invalid response."""


class MissingPriceDataError(PriceProviderError):
    """The provider answered, but without a usable price."""

class InvalidResponseError(MissingPriceDataError):
    """The provider returned malformed or invalid quote data."""


# ISO 4217 currencies; exchange-specific minor-unit codes are not currencies.
ISO_CURRENCIES = frozenset(
    """AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD
    BND BOB BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP
    COU CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS
    GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY
    KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA
    MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD
    OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK
    SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD
    TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST XAF XCD XOF XPF
    YER ZAR ZMW ZWG""".split()
)
SYMBOL_PATTERN = re.compile(r"(?:[A-Z0-9]+(?:[.-][A-Z0-9]+)*|[A-Z]{3}/[A-Z]{3})\Z")
EXCHANGE_CURRENCIES = {
    "WA": "PLN", "DE": "EUR", "L": "GBP", "PA": "EUR", "AS": "EUR",
    "MI": "EUR", "BR": "EUR", "LS": "EUR", "MC": "EUR", "HE": "EUR",
    "VI": "EUR", "IR": "EUR", "SW": "CHF", "ST": "SEK", "OL": "NOK",
    "CO": "DKK", "PR": "CZK", "AT": "EUR", "BD": "HUF",
    # XTB account-history suffixes mapped by YFinanceProvider.
    "FR": "EUR", "UK": "GBP", "US": "USD", "PL": "PLN",
}


def validate_symbol(symbol: str) -> str:
    if not isinstance(symbol, str):
        raise SymbolNotFoundError("Invalid symbol")
    symbol = symbol.strip().upper()
    if len(symbol) > 20 or not SYMBOL_PATTERN.fullmatch(symbol):
        raise SymbolNotFoundError("Invalid symbol")
    if "/" in symbol and any(part not in ISO_CURRENCIES for part in symbol.split("/")):
        raise SymbolNotFoundError("Unsupported currency pair")
    return symbol


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        if not Decimal(str(seconds)).is_finite():
            return None
        return max(0.0, seconds)
    except (ValueError, OverflowError):
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


class RequestThrottle:
    """A provider-wide limiter, also injectable to share a test clock."""

    def __init__(self, requests_per_minute: int, *, sleep=time.sleep, clock=time.monotonic):
        self.interval = 60.0 / requests_per_minute if requests_per_minute > 0 else 0.0
        self.sleep = sleep
        self.clock = clock
        self.lock = threading.Lock()
        self.last_request: float | None = None

    def wait(self) -> None:
        with self.lock:
            if self.last_request is not None:
                delay = self.last_request + self.interval - self.clock()
                if delay > 0:
                    self.sleep(delay)
            self.last_request = self.clock()


_SHARED_THROTTLES: dict[tuple[str, int], RequestThrottle] = {}
_THROTTLE_LOCK = threading.Lock()


def _throttle_for(source, requests_per_minute, sleep, clock, throttle):
    if throttle is not None:
        return throttle
    if sleep is not time.sleep or clock is not time.monotonic:
        return RequestThrottle(requests_per_minute, sleep=sleep, clock=clock)
    with _THROTTLE_LOCK:
        return _SHARED_THROTTLES.setdefault(
            (source, requests_per_minute), RequestThrottle(requests_per_minute)
        )


@dataclass(frozen=True)
class PriceQuote:
    symbol: str
    price: Decimal
    currency: str | None
    timestamp: datetime  # naive UTC
    source: str
    adjusted: bool | None = None

    @property
    def trading_date(self) -> date:
        return self.timestamp.date()


def _parse_price(value: object, symbol: str) -> Decimal:
    if value is None or isinstance(value, bool) or value == "":
        raise InvalidResponseError("No price returned")
    try:
        price = Decimal(str(value).strip())
    except InvalidOperation:
        raise InvalidResponseError("Invalid price returned") from None
    if not price.is_finite() or price <= 0:
        raise InvalidResponseError("Invalid price returned")
    return price


def _parse_timestamp(payload: dict[str, Any], symbol: str) -> datetime:
    """Daily bars ("2026-10-02") are stored as midnight UTC of the trading
    date; otherwise the UNIX ``timestamp`` is used; naive datetimes are
    assumed to be UTC."""
    raw_datetime = payload.get("datetime")
    text = raw_datetime.strip() if isinstance(raw_datetime, str) else ""
    parsed: datetime | None = None
    if text:
        try:
            if len(text) == 10:
                day = date.fromisoformat(text)
                return datetime(day.year, day.month, day.day)
            parsed = datetime.fromisoformat(text)
        except ValueError:
            parsed = None
    if parsed is not None and parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    raw_timestamp = payload.get("timestamp")
    if isinstance(raw_timestamp, int) and not isinstance(raw_timestamp, bool):
        try:
            return datetime.fromtimestamp(raw_timestamp, timezone.utc).replace(tzinfo=None)
        except (ValueError, OverflowError, OSError):
            raise InvalidResponseError("Invalid quote timestamp") from None
    if parsed is not None:
        return parsed
    raise InvalidResponseError("No quote timestamp returned")


def _parse_currency(payload: dict[str, Any]) -> str | None:
    currency = payload.get("currency") or payload.get("currency_quote")
    if isinstance(currency, str) and currency.strip().upper() in ISO_CURRENCIES:
        return currency.strip().upper()
    return None


class TwelveDataProvider:
    """Adapter for the Twelve Data REST API (https://twelvedata.com/docs).

    Requests are throttled to ``requests_per_minute`` so that a refresh of
    many symbols stays within the plan's per-minute credit limit. The API key
    is sent in the ``Authorization`` header, never in the URL.
    """

    source = TWELVE_DATA_SOURCE

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = TWELVE_DATA_BASE_URL,
        timeout: float = 10.0,
        requests_per_minute: int = TWELVE_DATA_FREE_REQUESTS_PER_MINUTE,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        throttle: RequestThrottle | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ProviderConfigurationError("TWELVE_DATA_API_KEY is not set")
        self._headers = {"Authorization": f"apikey {api_key.strip()}"}
        self._base_url = base_url.rstrip("/")
        self._timeout = min(max(timeout, 0.1), 10.0)
        self._client = client or httpx.Client(timeout=self._timeout)
        self._limiter = _throttle_for(self.source, requests_per_minute, sleep, clock, throttle)
        self._today = today

    def close(self) -> None:
        self._client.close()

    def _throttle(self) -> None:
        self._limiter.wait()

    def _request(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        self._throttle()
        symbol = params.get("symbol", "")
        try:
            response = self._client.get(
                f"{self._base_url}{path}", params=params, headers=self._headers,
                timeout=self._timeout,
            )
        except httpx.TimeoutException:
            raise ProviderNetworkError(
                f"Twelve Data request for {symbol} timed out"
            ) from None
        except httpx.HTTPError:
            raise ProviderNetworkError(
                f"Twelve Data request for {symbol} failed"
            ) from None

        retry_after = parse_retry_after(response.headers.get("Retry-After"))
        try:
            payload = response.json(parse_float=Decimal)
        except ValueError:
            payload = None
        if response.status_code >= 400:
            message = payload.get("message") if isinstance(payload, dict) else None
            self._raise_for_error(
                response.status_code, message[:300] if isinstance(message, str) else "",
                symbol, retry_after,
            )
        if not isinstance(payload, dict):
            raise InvalidResponseError("Invalid response from Twelve Data")

        if payload.get("status") == "error":
            code = payload.get("code", response.status_code)
            raw_message = payload.get("message")
            message = raw_message[:300] if isinstance(raw_message, str) else ""
            self._raise_for_error(code, message, symbol, retry_after)
        return payload

    @staticmethod
    def _raise_for_error(
        code: object, message: str, symbol: str, retry_after: float | None = None,
        provider: str = "Twelve Data",
    ) -> None:
        try:
            code = int(code)
        except (TypeError, ValueError, OverflowError):
            code = 0
        detail = f"{provider} error (HTTP {code})"
        if code == 429:
            raise RateLimitError(detail, retry_after)
        if code == 401:
            raise ProviderConfigurationError(detail)
        if code == 403 or (code in (400, 404) and _plan_denied(message)):
            raise PermissionDeniedError(detail)
        if code in (400, 404):
            raise SymbolNotFoundError(detail)
        if isinstance(code, int) and code >= 500:
            raise ProviderNetworkError(detail)
        raise PriceProviderError(detail)

    def get_daily_quote(self, symbol: str, *, trading_date: date | None = None) -> PriceQuote:
        """Return the latest quote or an exact historical daily close."""
        symbol = validate_symbol(symbol)
        provider_symbol, mic_code = TWELVE_DATA_SYMBOLS.get(symbol, (symbol, None))
        market_params = {"mic_code": mic_code} if mic_code else {}
        if trading_date is not None:
            params = {
                "symbol": provider_symbol, "interval": "1day", "adjust": "none",
                "start_date": trading_date.isoformat(), "end_date": trading_date.isoformat(),
                **market_params,
            }
            bars = self._request("/time_series", params)
            meta = bars.get("meta")
            values = bars.get("values")
            if not isinstance(meta, dict) or not isinstance(values, list):
                raise InvalidResponseError("Invalid Twelve Data historical response")
            if "symbol" in meta:
                returned_symbol = meta["symbol"]
                if not isinstance(returned_symbol, str) or returned_symbol.strip().upper() != provider_symbol:
                    raise InvalidResponseError("Twelve Data returned a different symbol")
            returned_mic = meta.get("mic_code")
            if mic_code and str(returned_mic or "").strip().upper() != mic_code:
                raise InvalidResponseError("Twelve Data returned a different exchange")
            completed = []
            for bar in values:
                if not isinstance(bar, dict):
                    raise InvalidResponseError("Invalid Twelve Data historical bar")
                timestamp = _parse_timestamp(bar, symbol)
                if timestamp.date() == trading_date:
                    completed.append((timestamp, bar))
            if not completed:
                raise MissingPriceDataError("Twelve Data has no completed daily close")
            timestamp, bar = max(completed, key=lambda entry: entry[0])
            currency = _parse_currency(meta)
            if currency is None and "/" in symbol:
                currency = symbol.split("/")[1]
            return PriceQuote(
                symbol, _parse_price(bar.get("close"), symbol), currency,
                timestamp, self.source, adjusted=None,
            )
        payload = self._request(
            "/quote", {"symbol": provider_symbol, "interval": "1day", **market_params},
        )
        if "symbol" in payload:
            returned_symbol = payload["symbol"]
            if not isinstance(returned_symbol, str) or returned_symbol.strip().upper() != provider_symbol:
                raise InvalidResponseError("Twelve Data returned a different symbol")
        returned_mic = payload.get("mic_code")
        if mic_code and str(returned_mic or "").strip().upper() != mic_code:
            raise InvalidResponseError("Twelve Data returned a different exchange")
        currency = _parse_currency(payload)
        if currency is None and "/" in symbol:
            currency = symbol.split("/")[1]
        return PriceQuote(
            symbol=symbol,
            price=_parse_price(payload.get("close"), symbol),
            currency=currency,
            timestamp=_parse_timestamp(payload, symbol),
            source=self.source,
        )

    def get_exchange_rate(
        self, from_currency: str, to_currency: str, *, trading_date: date | None = None,
    ) -> PriceQuote:
        """Return the daily rate: 1 ``from_currency`` = rate ``to_currency``."""
        quote = self.get_daily_quote(
            f"{from_currency}/{to_currency}", **({"trading_date": trading_date} if trading_date else {}),
        )
        return PriceQuote(
            symbol=quote.symbol,
            price=quote.price,
            currency=to_currency.strip().upper(),
            timestamp=quote.timestamp,
            source=quote.source,
            adjusted=quote.adjusted,
        )


NBP_BASE_URL = "https://api.nbp.pl/api/exchangerates"
NBP_SOURCE = "nbp"


class NbpProvider:
    """NBP Web API table A mid rates for forex pairs (primary FX source).

    Direct ``CCY/PLN`` uses the published mid. ``PLN/CCY`` inverts it.
    Non-PLN crosses triangulate via PLN from the same table/date.
    """

    source = NBP_SOURCE

    def __init__(
        self,
        *,
        base_url: str = NBP_BASE_URL,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
        requests_per_minute: int = 30,
        sleep=time.sleep,
        clock=time.monotonic,
        throttle: RequestThrottle | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = min(max(timeout, 0.1), 10.0)
        self._client = client or httpx.Client(timeout=self._timeout)
        self._limiter = _throttle_for(self.source, requests_per_minute, sleep, clock, throttle)
        self._today = today
        self._headers = {"Accept": "application/json"}

    def close(self) -> None:
        self._client.close()

    def _request(self, path: str) -> Any:
        self._limiter.wait()
        try:
            response = self._client.get(
                f"{self._base_url}{path}",
                headers=self._headers,
                timeout=self._timeout,
            )
        except httpx.TimeoutException:
            raise ProviderNetworkError("NBP request timed out") from None
        except httpx.HTTPError:
            raise ProviderNetworkError("NBP request failed") from None
        if response.status_code >= 400:
            TwelveDataProvider._raise_for_error(
                response.status_code, "", "",
                parse_retry_after(response.headers.get("Retry-After")),
                provider="NBP",
            )
        try:
            payload = response.json(parse_float=Decimal)
        except ValueError:
            raise InvalidResponseError("Invalid NBP response") from None
        return payload

    def _rate_path(self, code: str, trading_date: date | None) -> str:
        code = code.lower()
        if trading_date is None:
            return f"/rates/a/{code}/"
        return f"/rates/a/{code}/{trading_date.isoformat()}/"

    def _table_path(self, trading_date: date | None) -> str:
        if trading_date is None:
            return "/tables/a/"
        return f"/tables/a/{trading_date.isoformat()}/"

    def _parse_mid_rate(self, payload: dict[str, Any], code: str) -> tuple[Decimal, date]:
        if not isinstance(payload, dict):
            raise InvalidResponseError("Invalid NBP response")
        returned = payload.get("code")
        if isinstance(returned, str) and returned.strip().upper() != code:
            raise InvalidResponseError("NBP returned a different currency")
        rates = payload.get("rates")
        if not isinstance(rates, list) or not rates:
            raise MissingPriceDataError("NBP has no mid rate")
        entry = rates[0]
        if not isinstance(entry, dict):
            raise InvalidResponseError("Invalid NBP rate entry")
        raw_date = entry.get("effectiveDate")
        if not isinstance(raw_date, str):
            raise InvalidResponseError("Invalid NBP effective date")
        try:
            day = date.fromisoformat(raw_date)
        except ValueError:
            raise InvalidResponseError("Invalid NBP effective date") from None
        return _parse_price(entry.get("mid"), code), day

    def _parse_table(self, payload: Any) -> tuple[dict[str, Decimal], date]:
        if not isinstance(payload, list) or not payload:
            raise InvalidResponseError("Invalid NBP table response")
        table = payload[0]
        if not isinstance(table, dict):
            raise InvalidResponseError("Invalid NBP table response")
        raw_date = table.get("effectiveDate")
        if not isinstance(raw_date, str):
            raise InvalidResponseError("Invalid NBP effective date")
        try:
            day = date.fromisoformat(raw_date)
        except ValueError:
            raise InvalidResponseError("Invalid NBP effective date") from None
        rates = table.get("rates")
        if not isinstance(rates, list) or not rates:
            raise MissingPriceDataError("NBP has no mid rates")
        by_code: dict[str, Decimal] = {}
        for entry in rates:
            if not isinstance(entry, dict):
                raise InvalidResponseError("Invalid NBP rate entry")
            code = entry.get("code")
            if not isinstance(code, str):
                raise InvalidResponseError("Invalid NBP currency code")
            by_code[code.strip().upper()] = _parse_price(entry.get("mid"), code)
        return by_code, day

    def _fetch_mid(self, code: str, trading_date: date | None) -> tuple[Decimal, date]:
        payload = self._request(self._rate_path(code, trading_date))
        mid, day = self._parse_mid_rate(payload, code)
        if trading_date is not None and day != trading_date:
            raise MissingPriceDataError("NBP returned a different trading date")
        return mid, day

    def _fetch_table(self, trading_date: date | None) -> tuple[dict[str, Decimal], date]:
        payload = self._request(self._table_path(trading_date))
        rates, day = self._parse_table(payload)
        if trading_date is not None and day != trading_date:
            raise MissingPriceDataError("NBP returned a different trading date")
        return rates, day

    def get_daily_quote(self, symbol: str, *, trading_date: date | None = None) -> PriceQuote:
        symbol = validate_symbol(symbol)
        if "/" not in symbol:
            raise SymbolNotFoundError("NBP only supports forex pairs")
        base, quote = symbol.split("/")
        if base == quote:
            raise SymbolNotFoundError("Unsupported currency pair")
        if quote == "PLN":
            mid, day = self._fetch_mid(base, trading_date)
            price, currency = mid, "PLN"
        elif base == "PLN":
            mid, day = self._fetch_mid(quote, trading_date)
            price, currency = (Decimal(1) / mid), quote
        else:
            rates, day = self._fetch_table(trading_date)
            try:
                base_mid = rates[base]
                quote_mid = rates[quote]
            except KeyError:
                raise SymbolNotFoundError("NBP does not list this currency") from None
            price, currency = (base_mid / quote_mid), quote
        if not price.is_finite() or price <= 0:
            raise InvalidResponseError("Invalid price returned")
        return PriceQuote(
            symbol, price, currency,
            datetime.combine(day, datetime.min.time()), self.source,
        )


class StooqProvider:
    """Completed historical daily bars for explicitly supported exchanges."""

    source = "stooq"
    _currencies = {"WA": "PLN", "DE": "EUR"}

    def __init__(
        self, *, client: httpx.Client | None = None, timeout: float = 3.0,
        requests_per_minute: int = 30, sleep=time.sleep, clock=time.monotonic,
        throttle: RequestThrottle | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        self._timeout = min(max(timeout, 0.1), 10.0)
        self._client = client or httpx.Client(timeout=self._timeout)
        self._limiter = _throttle_for(self.source, requests_per_minute, sleep, clock, throttle)
        self._today = today

    def close(self) -> None:
        self._client.close()

    def get_daily_quote(self, symbol: str, *, trading_date: date | None = None) -> PriceQuote:
        symbol = validate_symbol(symbol)
        ticker, separator, exchange = symbol.rpartition(".")
        if not separator or exchange not in self._currencies or "/" in symbol:
            raise SymbolNotFoundError("Stooq does not support this exchange")
        if exchange == "WA" and "." in ticker:
            raise SymbolNotFoundError("Stooq does not support nested Warsaw suffixes")
        mapped = ticker.lower() if exchange == "WA" else symbol.lower()
        today = self._today()
        earliest = trading_date or today - timedelta(days=31)
        latest = trading_date or today
        self._limiter.wait()
        try:
            response = self._client.get(
                "https://stooq.pl/q/d/l/",
                params={
                    "s": mapped, "i": "d", "d1": earliest.strftime("%Y%m%d"),
                    "d2": latest.strftime("%Y%m%d"),
                },
                timeout=self._timeout,
            )
        except httpx.HTTPError:
            raise ProviderNetworkError("Stooq request failed") from None
        if response.status_code >= 400:
            TwelveDataProvider._raise_for_error(
                response.status_code, "", symbol,
                parse_retry_after(response.headers.get("Retry-After")),
                provider="Stooq",
            )
        try:
            if response.text.strip() in ("No data", "No data."):
                raise SymbolNotFoundError("Stooq has no daily data")
            reader = csv.DictReader(io.StringIO(response.text))
            if not {"Date", "Open", "High", "Low", "Close"}.issubset(reader.fieldnames or []):
                raise InvalidResponseError("Invalid Stooq CSV")
            rows = list(reader)
            if not rows:
                raise SymbolNotFoundError("Stooq has no daily data")
            bars = []
            for row in rows:
                if row["Close"] in ("N/D", "-", ""):
                    raise SymbolNotFoundError("Stooq has no daily data")
                day = date.fromisoformat(row["Date"])
                if len(row["Date"]) != 10 or not earliest <= day <= latest:
                    raise InvalidResponseError("Invalid Stooq trading date")
                bars.append((day, _parse_price(row["Close"], symbol)))
            day, price = max(bars, key=lambda bar: bar[0])
        except (ValueError, TypeError, AttributeError, csv.Error):
            raise InvalidResponseError("Invalid Stooq CSV") from None
        return PriceQuote(
            symbol, price, self._currencies[exchange],
            datetime.combine(day, datetime.min.time()), self.source,
        )


class YFinanceProvider:
    """Unadjusted daily bars, with currency from Yahoo metadata."""

    source = "yfinance"

    def __init__(
        self, *, ticker_factory: Callable | None = None,
        today: Callable[[], date] = date.today, requests_per_minute: int = 30,
        sleep=time.sleep, clock=time.monotonic, throttle: RequestThrottle | None = None,
    ) -> None:
        self._ticker_factory = ticker_factory
        self._session = None
        self._today = today
        self._limiter = _throttle_for(self.source, requests_per_minute, sleep, clock, throttle)

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    def _ticker(self, symbol: str):
        ticker, separator, exchange = symbol.rpartition(".")
        yahoo_aliases = {
            "PKO": "PKO.WA", "PKOBP": "PKO.WA", "PZU": "PZU.WA",
            "X7PS.DE": "X7PS.MI",
        }
        yahoo_suffix = {"FR": "PA", "UK": "L", "PL": "WA", "US": ""}.get(exchange)
        yahoo_symbol = (
            f"{ticker}.{yahoo_suffix}" if separator and yahoo_suffix else ticker
        ) if separator and exchange in {"FR", "UK", "PL", "US"} else symbol
        yahoo_symbol = yahoo_aliases.get(symbol, yahoo_symbol)
        if yahoo_symbol.endswith((".A", ".B")):
            yahoo_symbol = yahoo_symbol[:-2] + "-" + yahoo_symbol[-1]
        if self._ticker_factory is not None:
            return self._ticker_factory(yahoo_symbol)
        import yfinance
        from curl_cffi import requests

        if self._session is None:
            class BoundedSession(requests.Session):
                def request(self, *args, **kwargs):
                    # Yahoo's cookie/crumb and timezone fallback requests can
                    # otherwise use library defaults longer than history().
                    kwargs["timeout"] = 10
                    return super().request(*args, **kwargs)

            self._session = BoundedSession(impersonate="chrome")
        return yfinance.Ticker(yahoo_symbol, session=self._session)

    def get_daily_quote(self, symbol: str, *, trading_date: date | None = None) -> PriceQuote:
        symbol = validate_symbol(symbol)
        if "/" in symbol:
            raise SymbolNotFoundError("Yahoo forex is not supported")
        self._limiter.wait()
        try:
            ticker = self._ticker(symbol)
            period = {"period": "1mo"} if trading_date is None else {
                "start": trading_date.isoformat(),
                "end": (trading_date + timedelta(days=1)).isoformat(),
            }
            history = ticker.history(
                **period, interval="1d", auto_adjust=False,
                timeout=10, raise_errors=True,
            )
            if history.empty:
                raise SymbolNotFoundError("Yahoo has no daily data")
            # history() already fetched chart metadata. Avoid history_metadata,
            # which may issue an extra, implicit intraday network request.
            metadata = getattr(getattr(ticker, "_price_history", None), "_history_metadata", None)
            if not isinstance(metadata, dict):
                raise InvalidResponseError("Yahoo has no currency metadata")
            raw_currency = metadata.get("currency")
            minor_units = raw_currency in ("GBp", "GBX", "ZAc", "ILA")
            currency = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}.get(
                raw_currency, raw_currency
            )
            if currency not in ISO_CURRENCIES:
                raise InvalidResponseError("Yahoo returned an invalid currency")
            candidates = [
                (index.date(), row["Close"])
                for index, row in history.iterrows()
                if trading_date is None or index.date() == trading_date
            ]
            if not candidates:
                raise MissingPriceDataError("Yahoo has no completed daily close")
            day, close = max(candidates, key=lambda item: item[0])
            price = _parse_price(close, symbol)
            if minor_units:
                price /= Decimal(100)
            return PriceQuote(
                symbol, price, currency, datetime.combine(day, datetime.min.time()),
                self.source, adjusted=False,
            )
        except PriceProviderError:
            raise
        except ImportError:
            raise ProviderConfigurationError("yfinance is not installed") from None
        except Exception as exc:
            name = type(exc).__name__
            if name == "YFRateLimitError":
                response = getattr(exc, "response", None)
                headers = getattr(response, "headers", {})
                raise RateLimitError(
                    "Yahoo rate limit exceeded", parse_retry_after(headers.get("Retry-After"))
                ) from None
            if name in ("YFPricesMissingError", "YFTzMissingError"):
                raise SymbolNotFoundError("Yahoo has no data for this symbol") from None
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (401, 403):
                raise PermissionDeniedError("Yahoo denied access") from None
            if status == 429:
                headers = getattr(exc.response, "headers", {})
                raise RateLimitError(
                    "Yahoo rate limit exceeded", parse_retry_after(headers.get("Retry-After"))
                ) from None
            if isinstance(exc, (KeyError, ValueError, TypeError, AttributeError)):
                raise InvalidResponseError("Invalid Yahoo daily data") from None
            raise ProviderNetworkError("Yahoo request failed") from None
