"""Exchange-aware daily-close fallback, with bounded retries and cooldowns."""

import time
from datetime import date, datetime
from decimal import Decimal

from logging_config import get_logger
from instrument_logging import instrument_label
from prices.providers import (
    EXCHANGE_CURRENCIES,
    ISO_CURRENCIES,
    InvalidResponseError,
    PermissionDeniedError,
    PriceProviderError,
    PriceQuote,
    ProviderConfigurationError,
    ProviderNetworkError,
    RateLimitError,
    SymbolNotFoundError,
    validate_symbol,
)

logger = get_logger("prices.router")


class PriceProviderRouter:
    """Seven calendar days of tolerance includes weekends and market holidays.

    Rate-limited sources cool down without blocking other sources or symbols.
    Retry delays are at most four seconds. Retry-After controls how long a
    source is skipped, never how long the refresh blocks.
    Known adjusted/unadjusted closes and unknown adjustment status are retained.
    """

    def __init__(
        self, providers: dict, *, max_retries: int = 2,
        clock=time.monotonic, today=date.today, sleep=time.sleep,
    ) -> None:
        self.providers = dict(providers)
        self.max_retries = min(max(int(max_retries), 0), 2)
        self._clock = clock
        self._today = today
        self._sleep = sleep
        self._cooldowns: dict[str, float] = {}
        self._network_cooldowns: dict[str, float] = {}

    def close(self) -> None:
        for provider in self.providers.values():
            provider.close()

    def _routes(self, symbol: str, *, trading_date: date | None = None) -> tuple[str, ...]:
        if "/" in symbol:
            if "nbp" in self.providers:
                if trading_date is None:
                    return ("twelvedata", "nbp")
                return ("nbp", "twelvedata")
            return ("twelvedata",)
        if symbol in {"PKO.WA", "PZU.WA"}:
            return ("twelvedata", "yfinance")
        if "." not in symbol:
            return ("twelvedata", "yfinance")
        suffix = symbol.rsplit(".", 1)[1]
        if suffix in ("A", "B"):
            return ("twelvedata", "yfinance")
        if suffix == "WA":
            return ("stooq", "yfinance")
        if suffix in EXCHANGE_CURRENCIES:
            return ("yfinance", "stooq")
        raise SymbolNotFoundError("Unsupported exchange suffix")

    def _validate(
        self, quote: PriceQuote, symbol: str, source: str, *,
        trading_date: date | None = None,
    ) -> PriceQuote:
        if (
            not isinstance(quote, PriceQuote) or quote.symbol != symbol
            or quote.source != source or not isinstance(quote.price, Decimal)
            or not quote.price.is_finite() or quote.price <= 0
            or not isinstance(quote.currency, str) or quote.currency not in ISO_CURRENCIES
            or not isinstance(quote.timestamp, datetime)
            or (quote.adjusted is not None and not isinstance(quote.adjusted, bool))
        ):
            raise InvalidResponseError("Invalid daily quote")
        # Exact historical requests skip the live freshness window; the caller
        # still requires quote.trading_date == trading_date.
        if trading_date is None:
            age = (self._today() - quote.trading_date).days
            if age < 0 or age > 7:
                raise InvalidResponseError("Stale or future daily quote")
        elif quote.trading_date > self._today():
            raise InvalidResponseError("Stale or future daily quote")
        if "/" in symbol and quote.currency != symbol.split("/")[1]:
            raise InvalidResponseError("Invalid exchange-rate currency")
        return quote

    @staticmethod
    def _reason(error: PriceProviderError) -> str:
        # Never log upstream exception messages, including injected adapters'.
        if isinstance(error, PermissionDeniedError):
            return "permission_denied"
        if isinstance(error, SymbolNotFoundError):
            return "unsupported"
        if isinstance(error, RateLimitError):
            return "rate_limited"
        if isinstance(error, ProviderNetworkError):
            return "network"
        if isinstance(error, ProviderConfigurationError):
            return "configuration"
        if isinstance(error, InvalidResponseError):
            return "invalid_response"
        return "missing_or_provider_error"

    def get_daily_quote(self, symbol: str, *, trading_date: date | None = None) -> PriceQuote:
        symbol = validate_symbol(symbol)
        label = instrument_label(symbol)
        errors: list[PriceProviderError] = []
        for source in self._routes(symbol, trading_date=trading_date):
            provider = self.providers.get(source)
            if provider is None:
                error = ProviderConfigurationError("Provider is not configured")
                errors.append(error)
                logger.warning("Price fallback provider=%s symbol=%s reason=configuration", source, label)
                continue
            if self._cooldowns.get(source, 0) > self._clock():
                errors.append(RateLimitError("Provider cooling down"))
                logger.warning("Price fallback provider=%s symbol=%s reason=rate_limited", source, label)
                continue
            if self._network_cooldowns.get(source, 0) > self._clock():
                errors.append(ProviderNetworkError("Provider temporarily unavailable"))
                logger.warning("Price fallback provider=%s symbol=%s reason=network_cooldown", source, label)
                continue
            for attempt in range(self.max_retries + 1):
                try:
                    quote = self._validate(
                        provider.get_daily_quote(
                            symbol,
                            **({"trading_date": trading_date} if trading_date else {}),
                        ),
                        symbol,
                        source,
                        trading_date=trading_date,
                    )
                    if trading_date is not None and quote.trading_date != trading_date:
                        raise InvalidResponseError("Provider returned a different trading date")
                    logger.info(
                        "Price quote provider=%s source=%s symbol=%s trading_date=%s",
                        source, quote.source, label, quote.trading_date.isoformat(),
                    )
                    return quote
                except PriceProviderError as exc:
                    error = exc
                except Exception:
                    error = PriceProviderError("Unexpected provider failure")
                if isinstance(error, RateLimitError):
                    delay = error.retry_after
                    if not isinstance(delay, (int, float)) or not Decimal(str(delay)).is_finite():
                        delay = 60.0
                    self._cooldowns[source] = self._clock() + max(delay, 0.0)
                logger.warning(
                    "Price fallback provider=%s symbol=%s reason=%s",
                    source, label, self._reason(error),
                )
                if isinstance(error, ProviderNetworkError) and source == "stooq":
                    self._network_cooldowns[source] = self._clock() + 60
                    errors.append(error)
                    break
                if isinstance(error, ProviderNetworkError) and attempt < self.max_retries:
                    self._sleep(min(2 ** attempt, 4))
                    continue
                errors.append(error)
                break
        if errors and all(
            isinstance(error, SymbolNotFoundError) and not isinstance(error, PermissionDeniedError)
            for error in errors
        ):
            raise SymbolNotFoundError(f"All providers report unsupported symbol {symbol}")
        reasons = ", ".join(sorted({self._reason(error) for error in errors}))
        raise PriceProviderError(f"No daily quote for {symbol} ({reasons})") from None

    def get_exchange_rate(
        self, from_currency: str, to_currency: str, *, trading_date: date | None = None,
    ) -> PriceQuote:
        return self.get_daily_quote(
            f"{from_currency}/{to_currency}", **({"trading_date": trading_date} if trading_date else {}),
        )
