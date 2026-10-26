"""Price refresh: fetches daily prices for every tracked symbol (portfolio and
watchlist) plus the FX rates needed to value them in the base currency, and
stores them in the ``price_history`` table."""

import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from logging_config import get_logger
from instrument_logging import instrument_label, instrument_log_context
from models import Instrument, Portfolio, PriceHistory, WatchedInstrument
from prices.providers import (
    TWELVE_DATA_FREE_REQUESTS_PER_MINUTE,
    PriceProviderError,
    PriceQuote,
    ProviderConfigurationError,
    RateLimitError,
    TwelveDataProvider,
)
from prices.router import PriceProviderRouter


logger = get_logger("prices.service")

DEFAULT_BASE_CURRENCY = "PLN"
RATE_LIMIT_SKIPPED = "skipped: Twelve Data rate limit exceeded"
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class RefreshInProgressError(Exception):
    """Another price refresh (manual or scheduled) is already running."""


@dataclass
class RefreshFailure:
    symbol: str
    reason: str


@dataclass
class RefreshSummary:
    base_currency: str
    started_at: datetime
    finished_at: datetime | None = None
    requested: list[str] = field(default_factory=list)
    refreshed: list[PriceQuote] = field(default_factory=list)
    failed: list[RefreshFailure] = field(default_factory=list)


# ============================================================================
# Configuration
# ============================================================================

def get_base_currency() -> str:
    value = (os.getenv("BASE_CURRENCY") or DEFAULT_BASE_CURRENCY).strip().upper()
    if not _CURRENCY_RE.match(value):
        logger.warning(
            "Invalid BASE_CURRENCY=%r, using %s", value, DEFAULT_BASE_CURRENCY
        )
        return DEFAULT_BASE_CURRENCY
    return value


def _requests_per_minute() -> int:
    value = os.getenv("TWELVE_DATA_REQUESTS_PER_MINUTE", "").strip()
    if not value:
        return TWELVE_DATA_FREE_REQUESTS_PER_MINUTE
    try:
        return max(int(value), 0)
    except ValueError:
        logger.warning(
            "Invalid TWELVE_DATA_REQUESTS_PER_MINUTE=%r, using %d",
            value,
            TWELVE_DATA_FREE_REQUESTS_PER_MINUTE,
        )
        return TWELVE_DATA_FREE_REQUESTS_PER_MINUTE


_provider: PriceProviderRouter | None = None
_provider_lock = threading.Lock()


def get_price_provider() -> PriceProviderRouter | None:
    """Shared router and provider throttles for API requests and scheduler."""
    global _provider
    api_key = os.getenv("TWELVE_DATA_API_KEY", "").strip()
    with _provider_lock:
        if _provider is None:
            from prices.providers import StooqProvider, YFinanceProvider

            providers = {}
            if api_key:
                providers["twelvedata"] = TwelveDataProvider(
                    api_key, requests_per_minute=_requests_per_minute()
                )
            if os.getenv("YFINANCE_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}:
                providers["yfinance"] = YFinanceProvider()
            if os.getenv("STOOQ_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}:
                providers["stooq"] = StooqProvider()
            if not providers:
                return None
            _provider = PriceProviderRouter(providers)
        return _provider


def close_price_provider() -> None:
    global _provider
    with _provider_lock:
        if _provider is not None:
            _provider.close()
            _provider = None


# ============================================================================
# Storage and conversion
# ============================================================================

def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def store_quote(db: Session, quote: PriceQuote, currency: str | None) -> PriceHistory:
    """Insert or update the price for (symbol, timestamp, source)."""
    row = db.scalar(
        select(PriceHistory).where(
            PriceHistory.symbol == quote.symbol,
            PriceHistory.timestamp == quote.timestamp,
            PriceHistory.source == quote.source,
        )
    )
    if row is None:
        row = PriceHistory(
            symbol=quote.symbol, timestamp=quote.timestamp, source=quote.source
        )
        db.add(row)
    row.price = quote.price
    row.currency = currency
    row.fetched_at = _utcnow()
    row.trading_date = quote.timestamp.date()
    row.adjusted = quote.adjusted
    row.instrument_id = db.scalar(
        select(Instrument.id).where(Instrument.symbol == quote.symbol)
    )
    return row


def latest_price(db: Session, symbol: str) -> PriceHistory | None:
    return db.scalar(
        select(PriceHistory)
        .where(PriceHistory.symbol == symbol)
        .order_by(PriceHistory.timestamp.desc(), PriceHistory.fetched_at.desc())
        .limit(1)
    )


def latest_fx_rate(db: Session, from_currency: str, to_currency: str) -> Decimal | None:
    """Latest stored rate (1 ``from_currency`` = rate ``to_currency``)."""
    if from_currency == to_currency:
        return Decimal(1)
    row = latest_price(db, f"{from_currency}/{to_currency}")
    if row is not None:
        return Decimal(row.price)
    inverse = latest_price(db, f"{to_currency}/{from_currency}")
    if inverse is not None and Decimal(inverse.price) > 0:
        return Decimal(1) / Decimal(inverse.price)
    return None


def convert_to_base(price: Decimal, rate: Decimal) -> Decimal:
    return (Decimal(price) * Decimal(rate)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


# ============================================================================
# Refresh
# ============================================================================

def tracked_symbols(db: Session) -> list[str]:
    portfolio = db.scalars(select(Portfolio.symbol))
    watched = db.scalars(select(WatchedInstrument.symbol))
    return sorted({s.strip().upper() for s in [*portfolio, *watched] if s})


def _known_currencies(db: Session) -> dict[str, str]:
    """Currency per symbol from the portfolio, overridden by instruments."""
    currencies: dict[str, str] = {}
    for symbol, currency in db.execute(select(Portfolio.symbol, Portfolio.currency)):
        if currency:
            currencies[symbol] = currency
    for symbol, currency in db.execute(
        select(Instrument.symbol, Instrument.currency)
    ):
        if currency:
            currencies[symbol] = currency
    return currencies


_refresh_lock = threading.Lock()


def refresh_prices(
    db: Session,
    provider: TwelveDataProvider | PriceProviderRouter,
    base_currency: str | None = None,
    symbols: list[str] | None = None,
) -> RefreshSummary:
    """Fetch and store daily prices; a provider error for one symbol does not
    stop the others. The router handles provider cooldowns and fallback.
    Raises ``RefreshInProgressError``, ``ProviderConfigurationError`` and
    database errors (prices committed before the error are kept)."""
    if not _refresh_lock.acquire(blocking=False):
        raise RefreshInProgressError("A price refresh is already running")
    try:
        return _refresh(db, provider, base_currency or get_base_currency(), symbols)
    finally:
        _refresh_lock.release()


def _refresh(
    db: Session,
    provider: TwelveDataProvider | PriceProviderRouter,
    base_currency: str,
    symbols: list[str] | None,
) -> RefreshSummary:
    summary = RefreshSummary(base_currency=base_currency, started_at=_utcnow())
    summary.requested = symbols if symbols is not None else tracked_symbols(db)
    known_currencies = _known_currencies(db)
    names = dict(db.execute(select(Instrument.symbol, Instrument.name)).all())
    logger.info(
        "Price refresh started: symbols=%d base_currency=%s",
        len(summary.requested),
        base_currency,
        extra={"user_action": "prices.refresh"},
    )

    rate_limited = False
    needed_currencies: set[str] = set()

    def fetch(symbol: str, fetcher, fallback_currency: str | None) -> None:
        nonlocal rate_limited
        label = instrument_label(symbol, names.get(symbol))
        if rate_limited:
            summary.failed.append(RefreshFailure(symbol, RATE_LIMIT_SKIPPED))
            return
        try:
            with instrument_log_context(symbol, names.get(symbol)):
                quote = fetcher()
        except RateLimitError as exc:
            rate_limited = True
            logger.warning(
                "Price refresh stopped by rate limit at %s: %s",
                label,
                exc,
                extra={"user_action": "prices.refresh"},
            )
            summary.failed.append(RefreshFailure(symbol, str(exc)))
            return
        except ProviderConfigurationError:
            raise
        except PriceProviderError as exc:
            logger.warning(
                "Price not refreshed: symbol=%s error=%s %s",
                label,
                type(exc).__name__,
                exc,
                extra={"user_action": "prices.refresh"},
            )
            summary.failed.append(RefreshFailure(symbol, str(exc)))
            return
        currency = quote.currency or fallback_currency
        store_quote(db, quote, currency)
        db.commit()
        summary.refreshed.append(
            PriceQuote(
                quote.symbol, quote.price, currency, quote.timestamp, quote.source,
                adjusted=quote.adjusted,
            )
        )
        if currency and currency != base_currency:
            needed_currencies.add(currency)
        logger.debug(
            "Price refreshed: symbol=%s price=%s currency=%s timestamp=%s",
            instrument_label(quote.symbol, names.get(quote.symbol)),
            quote.price,
            currency,
            quote.timestamp,
        )

    try:
        for symbol in summary.requested:
            fetch(
                symbol,
                lambda symbol=symbol: provider.get_daily_quote(symbol),
                known_currencies.get(symbol),
            )
        refreshed_symbols = {quote.symbol for quote in summary.refreshed}
        for currency in sorted(needed_currencies):
            if f"{currency}/{base_currency}" in refreshed_symbols:
                continue
            fetch(
                f"{currency}/{base_currency}",
                lambda currency=currency: provider.get_exchange_rate(
                    currency, base_currency
                ),
                base_currency,
            )
    except Exception:
        db.rollback()
        raise

    summary.finished_at = _utcnow()
    logger.info(
        "Price refresh finished: requested=%d refreshed=%d failed=%d",
        len(summary.requested),
        len(summary.refreshed),
        len(summary.failed),
        extra={"user_action": "prices.refresh"},
    )
    return summary
