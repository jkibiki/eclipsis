"""Price refresh: fetches daily prices for every tracked symbol (portfolio and
watchlist) plus the FX rates needed to value them in the base currency, and
stores them in the ``price_history`` table."""

import os
import re
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from logging_config import get_logger
from instrument_logging import catalog_names, instrument_label, instrument_log_context
from models import Instrument, Portfolio, PortfolioLedgerEvent, PriceHistory, WatchedInstrument
from prices.fx import _register_pairs, ensure_fx_pairs, instrument_currencies
from prices.providers import (
    TWELVE_DATA_FREE_REQUESTS_PER_MINUTE,
    MissingPriceDataError,
    PriceProviderError,
    PriceQuote,
    ProviderConfigurationError,
    ProviderNetworkError,
    RateLimitError,
    TwelveDataProvider,
)
from prices.router import PriceProviderRouter
from services.time_display import warsaw_today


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
            from prices.providers import NbpProvider, StooqProvider, YFinanceProvider

            providers = {}
            if api_key:
                providers["twelvedata"] = TwelveDataProvider(
                    api_key, requests_per_minute=_requests_per_minute()
                )
            if os.getenv("NBP_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}:
                providers["nbp"] = NbpProvider()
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


def store_quote(
    db: Session, quote: PriceQuote, currency: str | None, *,
    fetched_at: datetime | None = None,
) -> PriceHistory:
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
    row.fetched_at = fetched_at if fetched_at is not None else _utcnow()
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
    direct = _direct_fx_rate(db, from_currency, to_currency)
    if direct is not None:
        return direct
    if "EUR" not in (from_currency, to_currency):
        to_eur = _direct_fx_rate(db, from_currency, "EUR")
        from_eur = _direct_fx_rate(db, "EUR", to_currency)
        if to_eur is not None and from_eur is not None:
            return to_eur * from_eur
    return None


def _direct_fx_rate(db: Session, from_currency: str, to_currency: str) -> Decimal | None:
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
    from services.portfolio_ledger import summarize_ledger

    events = list(db.scalars(select(PortfolioLedgerEvent)))
    ledger_symbols = {event.symbol for event in events if event.event_type in ("BUY", "SELL")}
    ledger_positions = summarize_ledger(events).positions
    portfolio = [
        symbol for symbol in db.scalars(
            select(Portfolio.symbol).where(Portfolio.quantity > 0)
        ) if symbol not in ledger_symbols
    ]
    portfolio.extend(
        position.symbol for position in ledger_positions
        if position.symbol in ledger_symbols and position.quantity > 0
    )
    watched = db.scalars(select(WatchedInstrument.symbol))
    forex = db.scalars(select(Instrument.symbol).where(Instrument.asset_type == "FOREX"))
    return sorted({s.strip().upper() for s in [*portfolio, *watched, *forex] if s})


def _known_currencies(db: Session) -> dict[str, str]:
    """Currency per symbol from the portfolio, overridden by instruments."""
    currencies: dict[str, str] = {}
    for symbol, currency in db.execute(select(Portfolio.symbol, Portfolio.currency)):
        if currency:
            currencies[symbol] = currency
    for event in db.scalars(
        select(PortfolioLedgerEvent).where(
            PortfolioLedgerEvent.event_type.in_(("BUY", "SELL"))
        ).order_by(
            PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id
        )
    ):
        currencies[event.symbol] = event.currency
    for symbol, currency, nominal_currency in db.execute(
        select(Instrument.symbol, Instrument.currency, Instrument.nominal_currency)
    ):
        if nominal_currency or currency:
            currencies[symbol] = nominal_currency or currency
    return currencies


_refresh_lock = threading.Lock()


def refresh_prices(
    db: Session,
    provider: TwelveDataProvider | PriceProviderRouter,
    base_currency: str | None = None,
    symbols: list[str] | None = None,
    *,
    trading_date: date | None = None,
) -> RefreshSummary:
    """Fetch and store daily prices; a provider error for one symbol does not
    stop the others. The router handles provider cooldowns and fallback.
    Raises ``RefreshInProgressError``, ``ProviderConfigurationError`` and
    database errors (prices committed before the error are kept)."""
    if not _refresh_lock.acquire(blocking=False):
        raise RefreshInProgressError("A price refresh is already running")
    try:
        return _refresh(db, provider, base_currency or get_base_currency(), symbols, trading_date)
    finally:
        _refresh_lock.release()


def refresh_now(
    db: Session, provider: TwelveDataProvider | PriceProviderRouter,
    base_currency: str | None = None,
) -> RefreshSummary:
    return refresh_prices(db, provider, base_currency)


def refresh_yesterday(
    db: Session, provider: TwelveDataProvider | PriceProviderRouter,
    base_currency: str | None = None,
) -> RefreshSummary:
    yesterday = warsaw_today() - timedelta(days=1)
    return refresh_prices(db, provider, base_currency, trading_date=yesterday)


def refresh_range(
    db: Session,
    provider: TwelveDataProvider | PriceProviderRouter,
    start: date,
    end: date,
    base_currency: str | None = None,
) -> list[RefreshSummary]:
    """Fetch/store prices for each calendar day in ``[start, end]`` (inclusive)."""
    if end < start:
        raise ValueError("end must be on or after start")
    summaries: list[RefreshSummary] = []
    day = start
    while day <= end:
        summaries.append(
            refresh_prices(db, provider, base_currency, trading_date=day)
        )
        day += timedelta(days=1)
    return summaries


def _refresh(
    db: Session,
    provider: TwelveDataProvider | PriceProviderRouter,
    base_currency: str,
    symbols: list[str] | None,
    trading_date: date | None,
) -> RefreshSummary:
    date_args = {"trading_date": trading_date} if trading_date is not None else {}
    snapshot_at = _utcnow()
    summary = RefreshSummary(base_currency=base_currency, started_at=snapshot_at)
    summary.requested = symbols if symbols is not None else tracked_symbols(db)
    known_currencies = _known_currencies(db)
    instruments = {
        item.symbol: item for item in db.execute(select(
            Instrument.symbol, Instrument.currency, Instrument.nominal_currency,
            Instrument.economic_currency, Instrument.asset_type,
        ))
    }
    names = catalog_names(db)
    logger.info(
        "Price refresh started: symbols=%d base_currency=%s",
        len(summary.requested),
        base_currency,
        extra={"user_action": "prices.refresh"},
    )

    rate_limited = False
    needed_currencies: set[str] = set()
    fetched: dict[str, PriceQuote | None] = {}
    cross_candidates: set[str] = set()

    def fetch(symbol: str, fetcher, fallback_currency: str | None) -> PriceQuote | None:
        nonlocal rate_limited
        if symbol in fetched:
            return fetched[symbol]
        fetched[symbol] = None
        label = instrument_label(symbol, names.get(symbol))
        if rate_limited:
            summary.failed.append(RefreshFailure(symbol, RATE_LIMIT_SKIPPED))
            return
        try:
            with instrument_log_context(symbol, names.get(symbol)):
                quote = fetcher()
                if trading_date is not None and quote.trading_date != trading_date:
                    raise MissingPriceDataError("No price for the requested trading date")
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
            if not isinstance(exc, ProviderNetworkError):
                cross_candidates.add(symbol)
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
        store_quote(db, quote, currency, fetched_at=snapshot_at)
        db.commit()
        summary.refreshed.append(
            PriceQuote(
                quote.symbol, quote.price, currency, quote.timestamp, quote.source,
                adjusted=quote.adjusted,
            )
        )
        fetched[symbol] = quote
        if currency and currency != base_currency:
            needed_currencies.add(currency)
        logger.debug(
            "Price refreshed: symbol=%s price=%s currency=%s timestamp=%s",
            instrument_label(quote.symbol, names.get(quote.symbol)),
            quote.price,
            currency,
            quote.timestamp,
        )
        return quote

    def fetch_fx(pair: str) -> None:
        from_currency, to_currency = pair.split("/")
        quote = fetch(
            pair,
            lambda: provider.get_exchange_rate(from_currency, to_currency, **date_args),
            to_currency,
        )
        if (
            quote is not None or pair not in cross_candidates or rate_limited
            or "EUR" in (from_currency, to_currency)
        ):
            return
        cross_pairs = (f"{from_currency}/EUR", f"EUR/{to_currency}")
        _register_pairs(db, cross_pairs)
        db.commit()
        for cross_pair in cross_pairs:
            source_currency, quote_currency = cross_pair.split("/")
            fetch(
                cross_pair,
                lambda source_currency=source_currency, quote_currency=quote_currency:
                    provider.get_exchange_rate(source_currency, quote_currency, **date_args),
                quote_currency,
            )

    try:
        for symbol in summary.requested:
            needed_currencies.update(
                currency for currency in instrument_currencies(
                    instruments.get(symbol), known_currencies.get(symbol),
                )
                if currency
            )
        ensure_fx_pairs(db, needed_currencies)
        db.commit()
        for symbol in summary.requested:
            instrument = instruments.get(symbol)
            if "/" in symbol and (instrument is None or instrument.asset_type == "FOREX"):
                fetch_fx(symbol)
            else:
                fetch(
                    symbol,
                    lambda symbol=symbol: provider.get_daily_quote(symbol, **date_args),
                    known_currencies.get(symbol),
                )
        ensure_fx_pairs(db, needed_currencies)
        db.commit()
        for currency in sorted(needed_currencies):
            if currency != base_currency:
                fetch_fx(f"{currency}/{base_currency}")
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
