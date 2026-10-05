"""Price provider adapters.

``TwelveDataProvider`` fetches daily quotes (stocks, ETFs and forex pairs such
as ``EUR/PLN``) from the Twelve Data ``/quote`` endpoint. Prices are parsed
as ``Decimal`` (never ``float``) and timestamps are returned as naive UTC
datetimes, matching the rest of the database.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx


TWELVE_DATA_BASE_URL = "https://api.twelvedata.com"
TWELVE_DATA_SOURCE = "twelvedata"
# Free ("Basic") plan: 8 API credits per minute, 800 per day.
TWELVE_DATA_FREE_REQUESTS_PER_MINUTE = 8


class PriceProviderError(Exception):
    """Base class for price provider errors."""


class ProviderConfigurationError(PriceProviderError):
    """The provider is not configured or rejected the API key."""


class RateLimitError(PriceProviderError):
    """The provider's rate limit (per minute or per day) was exceeded."""


class SymbolNotFoundError(PriceProviderError):
    """The symbol is unknown to the provider or not available on the plan."""


class ProviderNetworkError(PriceProviderError):
    """The provider could not be reached or returned an invalid response."""


class MissingPriceDataError(PriceProviderError):
    """The provider answered, but without a usable price."""


@dataclass(frozen=True)
class PriceQuote:
    symbol: str
    price: Decimal
    currency: str | None
    timestamp: datetime  # naive UTC
    source: str


def _parse_price(value: object, symbol: str) -> Decimal:
    if value is None or isinstance(value, bool) or value == "":
        raise MissingPriceDataError(f"No price returned for {symbol}")
    try:
        price = Decimal(str(value).strip())
    except InvalidOperation:
        raise MissingPriceDataError(
            f"Invalid price returned for {symbol}: {str(value)[:50]!r}"
        ) from None
    if not price.is_finite() or price <= 0:
        raise MissingPriceDataError(f"Invalid price returned for {symbol}: {price}")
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
        return datetime.fromtimestamp(raw_timestamp, timezone.utc).replace(
            tzinfo=None
        )
    if parsed is not None:
        return parsed
    raise MissingPriceDataError(f"No quote timestamp returned for {symbol}")


def _parse_currency(payload: dict[str, Any]) -> str | None:
    currency = payload.get("currency") or payload.get("currency_quote")
    if isinstance(currency, str) and len(currency.strip()) == 3:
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
    ) -> None:
        if not api_key or not api_key.strip():
            raise ProviderConfigurationError("TWELVE_DATA_API_KEY is not set")
        self._headers = {"Authorization": f"apikey {api_key.strip()}"}
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=timeout)
        self._min_interval = (
            60.0 / requests_per_minute if requests_per_minute > 0 else 0.0
        )
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._last_request: float | None = None

    def close(self) -> None:
        self._client.close()

    def _throttle(self) -> None:
        with self._lock:
            if self._last_request is not None and self._min_interval:
                wait = self._last_request + self._min_interval - self._clock()
                if wait > 0:
                    self._sleep(wait)
            self._last_request = self._clock()

    def _request(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        self._throttle()
        symbol = params.get("symbol", "")
        try:
            response = self._client.get(
                f"{self._base_url}{path}", params=params, headers=self._headers
            )
        except httpx.TimeoutException as exc:
            raise ProviderNetworkError(
                f"Twelve Data request for {symbol} timed out"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderNetworkError(
                f"Twelve Data request for {symbol} failed: {type(exc).__name__}"
            ) from exc

        try:
            payload = response.json(parse_float=Decimal)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            if response.status_code == 429:
                raise RateLimitError("Twelve Data rate limit exceeded")
            raise ProviderNetworkError(
                f"Invalid response from Twelve Data for {symbol}: "
                f"HTTP {response.status_code}"
            )

        if payload.get("status") == "error" or response.status_code >= 400:
            code = payload.get("code", response.status_code)
            message = str(payload.get("message") or "")[:300]
            self._raise_for_error(code, message, symbol)
        return payload

    @staticmethod
    def _raise_for_error(code: object, message: str, symbol: str) -> None:
        detail = f"Twelve Data error {code} for {symbol}"
        if message:
            detail = f"{detail}: {message}"
        if code == 429:
            raise RateLimitError(detail)
        if code == 401:
            raise ProviderConfigurationError(detail)
        if code in (400, 403, 404):
            raise SymbolNotFoundError(detail)
        if isinstance(code, int) and code >= 500:
            raise ProviderNetworkError(detail)
        raise PriceProviderError(detail)

    def get_daily_quote(self, symbol: str) -> PriceQuote:
        """Return the latest daily close for a stock, ETF or forex pair."""
        symbol = symbol.strip().upper()
        payload = self._request("/quote", {"symbol": symbol, "interval": "1day"})
        return PriceQuote(
            symbol=symbol,
            price=_parse_price(payload.get("close"), symbol),
            currency=_parse_currency(payload),
            timestamp=_parse_timestamp(payload, symbol),
            source=self.source,
        )

    def get_exchange_rate(self, from_currency: str, to_currency: str) -> PriceQuote:
        """Return the daily rate: 1 ``from_currency`` = rate ``to_currency``."""
        quote = self.get_daily_quote(f"{from_currency}/{to_currency}")
        return PriceQuote(
            symbol=quote.symbol,
            price=quote.price,
            currency=to_currency.strip().upper(),
            timestamp=quote.timestamp,
            source=quote.source,
        )
