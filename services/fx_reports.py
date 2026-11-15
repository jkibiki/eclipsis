"""Deterministic PLN valuations from stored quotes and current quantities."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from collections import defaultdict, deque

from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from models import (
    Instrument, Portfolio, PortfolioLedgerEvent, PriceHistory, WatchedInstrument,
)
from prices.fx import ensure_fx_pairs, instrument_currencies
from prices.service import latest_price
from services.portfolio_ledger import summarize_ledger


class Amounts(BaseModel):
    value_start: Decimal = Decimal(0)
    value_end: Decimal = Decimal(0)
    price_effect: Decimal = Decimal(0)
    fx_effect: Decimal = Decimal(0)
    total_change: Decimal = Decimal(0)
    value: Decimal = Decimal(0)


class CurrencyAmounts(Amounts):
    currency: str
    share: Decimal | None = None


class Position(BaseModel):
    symbol: str
    name: str | None = None
    asset_type: str | None = None
    quantity: Decimal
    status: str = "unpriced"
    currency: str | None = None
    fallback_used: bool = False
    value_start: Decimal | None = None
    value_end: Decimal | None = None
    price_effect: Decimal | None = None
    fx_effect: Decimal | None = None
    total_change: Decimal | None = None
    value: Decimal | None = None
    unpriced_reasons: list[str] = Field(default_factory=list)
    price_observations: list[dict] = Field(default_factory=list)
    fx_observations: list[dict] = Field(default_factory=list)


class DailyFxRate(BaseModel):
    pair: str
    latest_rate: Decimal | None = None
    change_percent: Decimal | None = None
    latest_date: date | None = None
    previous_date: date | None = None
    unavailable_reason: str | None = None


class PeriodFxRate(BaseModel):
    pair: str
    start_rate: Decimal | None = None
    end_rate: Decimal | None = None
    change_percent: Decimal | None = None


class CurrencyReport(BaseModel):
    base_currency: str = "PLN"
    period: dict[str, datetime | None]
    positions: list[Position]
    by_currency: list[CurrencyAmounts]
    total: Amounts
    missing_fx_pairs: list[str]
    auto_added_fx_pairs: list[str]
    unpriced_reasons: list[dict]
    daily_fx_rates: list[DailyFxRate] = Field(default_factory=list)
    period_fx_rates: list[PeriodFxRate] = Field(default_factory=list)


def _observation(row: PriceHistory) -> dict:
    return {
        "symbol": row.symbol, "timestamp": row.timestamp,
        "fetched_at": row.fetched_at,
        "source": row.source, "currency": row.currency, "price": Decimal(row.price),
    }


def _quote_day(row: PriceHistory) -> date:
    return row.trading_date or row.timestamp.date()


def _quote_day_expr():
    return func.coalesce(PriceHistory.trading_date, func.date(PriceHistory.timestamp))


def _normalize_day(value: date | datetime | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time.min)


class StoredQuotes:
    """Resolve instrument and FX quotes as-of a trade day (not fetch time)."""

    def __init__(self, db: Session):
        self.db = db
        self.cache = {}

    def at(self, symbol: str, timestamp: datetime) -> PriceHistory | None:
        key = (symbol, timestamp)
        if key not in self.cache:
            day = timestamp.date()
            day_expr = _quote_day_expr()
            self.cache[key] = self.db.scalar(
                select(PriceHistory)
                .where(PriceHistory.symbol == symbol, day_expr <= day)
                .order_by(
                    day_expr.desc(),
                    PriceHistory.timestamp.desc(),
                    PriceHistory.source.asc(),
                    PriceHistory.id.desc(),
                ).limit(1)
            )
        return self.cache[key]

    def pair(self, base: str, quote: str, timestamp: datetime):
        for symbol, inverse in ((f"{base}/{quote}", False), (f"{quote}/{base}", True)):
            row = self.at(symbol, timestamp)
            if row is not None and Decimal(row.price) > 0:
                rate = Decimal(row.price)
                return (Decimal(1) / rate if inverse else rate), [_observation(row)]
        return None, []

    def rate(self, currency: str, timestamp: datetime):
        if currency == "PLN":
            return Decimal(1), [], set()
        direct, observations = self.pair(currency, "PLN", timestamp)
        if direct is not None:
            return direct, observations, set()
        missing = {f"{currency}/PLN"}
        if currency != "EUR":
            first, first_rows = self.pair(currency, "EUR", timestamp)
            second, second_rows = self.pair("EUR", "PLN", timestamp)
            if first is not None and second is not None:
                return first * second, first_rows + second_rows, set()
            if first is None:
                missing.add(f"{currency}/EUR")
            if second is None:
                missing.add("EUR/PLN")
        return None, [], missing


class DailyQuotes(StoredQuotes):
    """Resolve the same direct/EUR crosses using exact quote days, not fetches."""

    def at(self, symbol: str, timestamp: datetime | None) -> PriceHistory | None:
        key = (symbol, timestamp)
        if key not in self.cache:
            if timestamp is None:
                self.cache[key] = latest_price(self.db, symbol)
            else:
                day = timestamp.date()
                start = datetime.combine(day, time.min)
                self.cache[key] = self.db.scalar(
                    select(PriceHistory).where(
                        PriceHistory.symbol == symbol,
                        or_(
                            PriceHistory.trading_date == day,
                            (PriceHistory.trading_date.is_(None))
                            & (PriceHistory.timestamp >= start)
                            & (PriceHistory.timestamp < start + timedelta(days=1)),
                        ),
                    ).order_by(
                        PriceHistory.timestamp.desc(), PriceHistory.fetched_at.desc(),
                        PriceHistory.source.asc(), PriceHistory.id.desc(),
                    ).limit(1)
                )
        return self.cache[key]

    def exchange_rate(self, pair: str, timestamp: datetime | None):
        base, quote = pair.split("/")
        if quote == "PLN":
            rate, observations, _ = self.rate(base, timestamp)
            return rate, observations
        return self.pair(base, quote, timestamp)


def _daily_fx_rates(db: Session) -> list[DailyFxRate]:
    holdings = _ledger_holdings(db)
    active = set(holdings) | set(db.scalars(select(WatchedInstrument.symbol)))
    instruments = {
        row.symbol: row for row in db.scalars(
            select(Instrument).where(Instrument.symbol.in_(active))
        )
    }
    currencies = {
        currency
        for symbol in active
        for currency in instrument_currencies(
            instruments.get(symbol),
            holdings[symbol].currency if symbol in holdings else None,
        )
        if currency and currency != "PLN"
    }
    quotes = DailyQuotes(db)
    pairs = {f"{currency}/PLN" for currency in currencies}
    pairs.update(
        symbol for symbol in active
        if symbol in instruments and instruments[symbol].asset_type == "FOREX"
        and symbol.count("/") == 1
    )
    rates = []
    for pair in sorted(pairs):
        item = DailyFxRate(pair=pair)
        rates.append(item)
        _, observations = quotes.exchange_rate(pair, None)
        if not observations:
            item.unavailable_reason = "missing_latest"
            continue
        # Cross legs must describe the same quote day; never mix stale legs.
        latest_rows = [quotes.at(row["symbol"], None) for row in observations]
        day = max(
            (_quote_day(row) if row is not None else observation["timestamp"].date())
            for row, observation in zip(latest_rows, observations)
        )
        boundary = datetime.combine(day, time.min)
        latest, _ = quotes.exchange_rate(pair, boundary)
        if latest is None:
            item.unavailable_reason = "missing_latest"
            continue
        item.latest_date = day
        item.previous_date = day - timedelta(days=1)
        item.latest_rate = latest
        previous, _ = quotes.exchange_rate(pair, boundary - timedelta(days=1))
        if previous is None:
            item.unavailable_reason = "missing_previous"
            continue
        item.change_percent = (latest - previous) / previous * Decimal(100)
    return rates


@dataclass(frozen=True)
class LedgerHolding:
    symbol: str
    quantity: Decimal
    currency: str
    cost_basis_base: Decimal


def _ledger_holdings(db: Session) -> dict[str, LedgerHolding]:
    events = list(db.scalars(select(PortfolioLedgerEvent).order_by(
        PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id,
    )))
    positions = summarize_ledger(events).positions
    grouped: dict[str, LedgerHolding] = {}
    for position in positions:
        if position.quantity <= 0:
            continue
        current = grouped.get(position.symbol)
        grouped[position.symbol] = LedgerHolding(
            symbol=position.symbol,
            quantity=position.quantity + (current.quantity if current else Decimal(0)),
            currency=position.currency,
            cost_basis_base=position.cost_basis_base
            + (current.cost_basis_base if current else Decimal(0)),
        )
    return grouped


def _period_fx_rates(
    quotes: StoredQuotes, pairs: list[str], start: datetime | None, end: datetime | None,
) -> list[PeriodFxRate]:
    rates = []
    for pair in pairs:
        item = PeriodFxRate(pair=pair)
        base, quote_currency = pair.split("/")
        for field, boundary in (("start_rate", start), ("end_rate", end)):
            if boundary is None:
                continue
            if quote_currency == "PLN":
                rate, _, _ = quotes.rate(base, boundary)
            else:
                rate, _ = quotes.pair(base, quote_currency, boundary)
            setattr(item, field, rate)
        if item.start_rate is not None and item.end_rate is not None:
            item.change_percent = (item.end_rate - item.start_rate) / item.start_rate * 100
        rates.append(item)
    return rates


def _holding_quote_days(db: Session, symbols: list[str]) -> list[date]:
    if not symbols:
        return []
    day_expr = _quote_day_expr()
    return [
        day
        for value in db.scalars(
            select(day_expr)
            .where(PriceHistory.symbol.in_(symbols))
            .distinct()
            .order_by(day_expr.desc())
            .limit(2)
        )
        if (day := _normalize_day(value)) is not None
    ]


def _report(db: Session, impact: bool) -> CurrencyReport:
    holdings = sorted(_ledger_holdings(db).values(), key=lambda row: row.symbol)
    instruments = {
        row.symbol: row for row in db.scalars(
            select(Instrument).where(Instrument.symbol.in_([holding.symbol for holding in holdings]))
        )
    }
    # Period uses trade days (trading_date / timestamp), never fetch snapshots.
    quote_days = _holding_quote_days(db, [holding.symbol for holding in holdings])
    end_day = quote_days[0] if quote_days else None
    start_day = quote_days[1] if len(quote_days) > 1 else None
    end = _day_start(end_day) if end_day else None
    start = _day_start(start_day) if start_day else None
    dates = [start, end] if impact else [end]
    quotes = StoredQuotes(db)
    currencies = set()
    for holding in holdings:
        currencies.update(instrument_currencies(instruments.get(holding.symbol), holding.currency))
    auto_added = ensure_fx_pairs(db, currencies)
    db.flush()
    positions = []
    missing = set()
    aggregates = {}
    total = Amounts()
    amount_fields = (
        ("value_start", "value_end", "price_effect", "fx_effect", "total_change")
        if impact else ("value",)
    )
    for holding in holdings:
        instrument = instruments.get(holding.symbol)
        economic, nominal = instrument_currencies(instrument, holding.currency)
        position = Position(
            symbol=holding.symbol,
            name=instrument.name if instrument else None,
            asset_type=instrument.asset_type if instrument else None,
            quantity=Decimal(holding.quantity),
        )
        positions.append(position)
        if any(date is None for date in dates):
            for currency in {economic, nominal} - {None}:
                _, _, missing_pairs = quotes.rate(currency, end or datetime.max)
                missing.update(missing_pairs)
            position.unpriced_reasons.append(
                "Two distinct instrument price measurements are required"
                if impact else "No instrument price measurements available"
            )
            continue
        rows = [quotes.at(holding.symbol, date) for date in dates]
        if any(row is None for row in rows):
            for currency in {economic, nominal} - {None}:
                for date in dates:
                    _, _, missing_pairs = quotes.rate(currency, date)
                    missing.update(missing_pairs)
            position.unpriced_reasons.append("Missing instrument price at comparison boundary")
            continue
        position.price_observations = [_observation(row) for row in rows]
        for currency in dict.fromkeys((economic, nominal)):
            if not currency:
                position.unpriced_reasons.append("Unknown valuation currency")
                continue
            prices, rates, base_values, observations = [], [], [], []
            errors = []
            for date, row in zip(dates, rows):
                quote_currency = row.currency or (
                    instrument.currency if instrument else None
                ) or holding.currency
                rate, fx_rows, missing_pairs = quotes.rate(currency, date)
                missing.update(missing_pairs)
                if rate is None:
                    errors.append(f"{currency}: missing FX to PLN at {date.isoformat()}")
                    continue
                if quote_currency == currency:
                    quote_rate = rate
                    quote_fx_rows = []
                else:
                    quote_rate, quote_fx_rows, missing_pairs = quotes.rate(quote_currency, date)
                    missing.update(missing_pairs)
                if quote_rate is None:
                    errors.append(
                        f"{currency}: cannot convert price in {quote_currency} at {date.isoformat()}"
                    )
                    continue
                if Decimal(row.price) < 0:
                    errors.append(f"{currency}: negative instrument price at {date.isoformat()}")
                    continue
                # Never relabel a nominal quote as an economic-currency quote.
                prices.append(Decimal(row.price) * quote_rate / rate)
                rates.append(rate)
                base_values.append(Decimal(holding.quantity) * Decimal(row.price) * quote_rate)
                observations.extend(fx_rows + quote_fx_rows)
            if errors:
                position.unpriced_reasons.extend(errors)
                continue
            position.status = "priced"
            position.currency = currency
            position.fallback_used = currency != economic
            position.fx_observations = observations
            quantity = Decimal(holding.quantity)
            if impact:
                p0, p1 = prices
                r0, r1 = rates
                position.value_start, position.value_end = base_values
                position.price_effect = quantity * (p1 - p0) * r0
                position.total_change = position.value_end - position.value_start
                # Residual form avoids Decimal division rounding breaking additivity.
                position.fx_effect = position.total_change - position.price_effect
            else:
                position.value = base_values[0]
                position.value_start = holding.cost_basis_base
                position.total_change = position.value - holding.cost_basis_base
            aggregate = aggregates.setdefault(currency, CurrencyAmounts(currency=currency))
            for field in amount_fields:
                value = getattr(position, field)
                setattr(aggregate, field, getattr(aggregate, field) + value)
                setattr(total, field, getattr(total, field) + value)
            if not impact and position.value_start is not None:
                aggregate.value_start += position.value_start
                aggregate.total_change += position.total_change
                total.value_start += position.value_start
                total.total_change += position.total_change
            break
    if not impact and total.value:
        for aggregate in aggregates.values():
            aggregate.share = aggregate.value / total.value
        priced = [p for p in positions if p.status == "priced"]
        # Wynik only when every priced position has a convertible cost basis.
        if not priced or any(p.value_start is None for p in priced):
            for position in priced:
                position.value_start = None
                position.total_change = None
            total.value_start = Decimal(0)
            total.total_change = Decimal(0)
            for aggregate in aggregates.values():
                aggregate.value_start = Decimal(0)
                aggregate.total_change = Decimal(0)
    daily_rates = _daily_fx_rates(db) if impact else []
    period_rates = (
        _period_fx_rates(quotes, [rate.pair for rate in daily_rates], start, end)
        if impact else []
    )
    db.commit()
    return CurrencyReport(
        period={"from": start if impact else None, "to": end},
        positions=positions, by_currency=[aggregates[c] for c in sorted(aggregates)],
        total=total, missing_fx_pairs=sorted(missing), auto_added_fx_pairs=auto_added,
        unpriced_reasons=[
            {"symbol": p.symbol, "reasons": p.unpriced_reasons}
            for p in positions if p.status == "unpriced"
        ],
        daily_fx_rates=daily_rates, period_fx_rates=period_rates,
    )


def fx_impact(db: Session) -> CurrencyReport:
    return _report(db, impact=True)


def currency_exposure(db: Session) -> CurrencyReport:
    return _report(db, impact=False)


class WeeklyResult(BaseModel):
    week_label: str
    week_start: date
    price_effect: Decimal | None = None
    fx_effect: Decimal | None = None
    fx_by_currency: dict[str, Decimal] = Field(default_factory=dict)
    total_change: Decimal | None = None
    status: str = "unpriced"
    unpriced_reasons: list[str] = Field(default_factory=list)


class ActivePortfolioTotal(BaseModel):
    start: date | None = None
    price_effect: Decimal | None = None
    fx_by_currency: dict[str, Decimal] = Field(default_factory=dict)
    total_change: Decimal | None = None
    dividends_net_base: Decimal = Decimal("0.00")
    complete: bool = True
    missing_prices_or_fx: list[str] = Field(default_factory=list)


class WeeklyResultsReport(BaseModel):
    base_currency: str = "PLN"
    notowanie: datetime | None = None
    weeks: list[WeeklyResult]
    fx_currencies: list[str] = Field(default_factory=list)
    missing_fx_pairs: list[str] = Field(default_factory=list)
    auto_added_fx_pairs: list[str] = Field(default_factory=list)
    active_portfolio_total: ActivePortfolioTotal | None = None


@dataclass(frozen=True)
class LedgerMark:
    price: Decimal
    rate_to_base: Decimal
    currency: str


def _monday_on_or_before(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _holding_mark_to_market(
    quotes: StoredQuotes,
    holding: Portfolio,
    instrument: Instrument | None,
    at: datetime,
    missing: set[str],
) -> tuple[Decimal, Decimal, Decimal, str, date] | None:
    """Return (economic price, FX rate to PLN, PLN value, currency, quote day)."""
    economic, nominal = instrument_currencies(instrument, holding.currency)
    row = quotes.at(holding.symbol, at)
    if row is None or Decimal(row.price) < 0:
        return None
    quote_day = _quote_day(row)
    for currency in dict.fromkeys((economic, nominal)):
        if not currency:
            continue
        quote_currency = row.currency or (
            instrument.currency if instrument else None
        ) or holding.currency
        rate, _, missing_pairs = quotes.rate(currency, at)
        missing.update(missing_pairs)
        if rate is None:
            continue
        if quote_currency == currency:
            quote_rate = rate
        else:
            quote_rate, _, missing_pairs = quotes.rate(quote_currency, at)
            missing.update(missing_pairs)
            if quote_rate is None:
                continue
        price = Decimal(row.price) * quote_rate / rate
        value = Decimal(holding.quantity) * Decimal(row.price) * quote_rate
        return price, rate, value, currency, quote_day
    return None


def _ledger_boundary_mark(
    quotes: StoredQuotes,
    symbol: str,
    fallback_currency: str,
    instrument: Instrument | None,
    at: datetime,
    missing: set[str],
) -> tuple[LedgerMark, date] | None:
    economic, nominal = instrument_currencies(instrument, fallback_currency)
    row = quotes.at(symbol, at)
    if row is None or Decimal(row.price) < 0:
        return None
    quote_currency = row.currency or (
        instrument.currency if instrument else None
    ) or fallback_currency
    for currency in dict.fromkeys((economic, nominal)):
        if not currency:
            continue
        rate, _, missing_pairs = quotes.rate(currency, at)
        missing.update(missing_pairs)
        if rate is None:
            continue
        if quote_currency == currency:
            quote_rate = rate
        else:
            quote_rate, _, missing_pairs = quotes.rate(quote_currency, at)
            missing.update(missing_pairs)
            if quote_rate is None:
                continue
        return LedgerMark(
            price=Decimal(row.price) * quote_rate / rate,
            rate_to_base=rate,
            currency=currency,
        ), _quote_day(row)
    return None


def _ledger_boundary_mark_in_currency(
    quotes: StoredQuotes,
    symbol: str,
    currency: str,
    instrument: Instrument | None,
    at: datetime,
    missing: set[str],
) -> tuple[LedgerMark, date] | None:
    row = quotes.at(symbol, at)
    if row is None or Decimal(row.price) < 0:
        return None
    quote_currency = row.currency or (
        instrument.currency if instrument else None
    ) or currency
    rate, _, missing_pairs = quotes.rate(currency, at)
    missing.update(missing_pairs)
    if rate is None:
        return None
    if quote_currency == currency:
        quote_rate = rate
    else:
        quote_rate, _, missing_pairs = quotes.rate(quote_currency, at)
        missing.update(missing_pairs)
        if quote_rate is None:
            return None
    return LedgerMark(
        price=Decimal(row.price) * quote_rate / rate,
        rate_to_base=rate,
        currency=currency,
    ), _quote_day(row)


def _ledger_trade_mark(
    quotes: StoredQuotes,
    event: PortfolioLedgerEvent,
    instrument: Instrument | None,
    missing: set[str],
) -> LedgerMark | None:
    if event.unit_price is None:
        return None
    economic, nominal = instrument_currencies(instrument, event.currency)
    trade_rate = Decimal(event.fx_rate_to_base or 1)
    for currency in dict.fromkeys((economic, nominal, event.currency)):
        if not currency:
            continue
        if currency == event.currency:
            return LedgerMark(
                price=Decimal(event.unit_price),
                rate_to_base=trade_rate,
                currency=currency,
            )
        rate, _, missing_pairs = quotes.rate(currency, event.occurred_at)
        missing.update(missing_pairs)
        if rate is not None:
            return LedgerMark(
                price=Decimal(event.unit_price) * trade_rate / rate,
                rate_to_base=rate,
                currency=currency,
            )
    return None


def _active_portfolio_total(
    events: list[PortfolioLedgerEvent],
    instruments: dict[str, Instrument],
    quotes: StoredQuotes,
    as_of: date,
) -> ActivePortfolioTotal:
    end = _day_start(as_of + timedelta(days=1)) - timedelta(microseconds=1)
    as_of_events = [event for event in events if event.occurred_at <= end]
    dividends_net_base = sum(
        (
            position.dividends_net_base
            for position in summarize_ledger(as_of_events).positions
            if position.quantity > 0
        ),
        Decimal("0.00"),
    )
    lots: dict[tuple[str, str, str], deque[list]] = defaultdict(deque)
    missing: set[str] = set()

    for event in as_of_events:
        if event.event_type not in {"BUY", "SELL"} or event.quantity is None:
            continue
        key = (event.symbol, event.broker or "", event.account_type or "")
        quantity = Decimal(event.quantity)
        if event.event_type == "BUY":
            purchase_missing: set[str] = set()
            mark = _ledger_trade_mark(
                quotes, event, instruments.get(event.symbol), purchase_missing,
            )
            lots[key].append([
                quantity, event.currency, mark, event.occurred_at.date(), purchase_missing,
            ])
            continue
        remaining = quantity
        while remaining > 0 and lots[key]:
            lot = lots[key][0]
            used = min(remaining, lot[0])
            remaining -= used
            lot[0] -= used
            if lot[0] == 0:
                lots[key].popleft()
        if remaining > 0:
            missing.add(event.symbol)

    current_marks: dict[tuple[str, str], LedgerMark | None] = {}
    price_effect = Decimal(0)
    fx_by_currency: dict[str, Decimal] = defaultdict(Decimal)
    total_change = Decimal(0)
    start = None
    for (symbol, _, _), symbol_lots in lots.items():
        for quantity, currency, purchase_mark, purchase_date, purchase_missing in symbol_lots:
            if quantity <= 0:
                continue
            start = min(start, purchase_date) if start is not None else purchase_date
            if purchase_mark is None:
                missing.add(symbol)
                missing.update(purchase_missing)
                continue
            mark_key = (symbol, purchase_mark.currency)
            if mark_key not in current_marks:
                result = _ledger_boundary_mark_in_currency(
                    quotes, symbol, purchase_mark.currency,
                    instruments.get(symbol), end, missing,
                )
                current_marks[mark_key] = result[0] if result is not None else None
            current = current_marks[mark_key]
            if current is None:
                missing.add(symbol)
                continue
            if purchase_mark.currency != current.currency:
                missing.add(symbol)
                continue
            price = quantity * (
                current.price - purchase_mark.price
            ) * purchase_mark.rate_to_base
            total = quantity * (
                current.price * current.rate_to_base
                - purchase_mark.price * purchase_mark.rate_to_base
            )
            price_effect += price
            total_change += total
            if current.currency != "PLN":
                fx_by_currency[current.currency] += total - price

    complete = not missing
    if not complete:
        return ActivePortfolioTotal(
            start=start, complete=False, missing_prices_or_fx=sorted(missing),
            dividends_net_base=dividends_net_base,
        )
    return ActivePortfolioTotal(
        start=start,
        price_effect=price_effect.quantize(Decimal("0.01"), ROUND_HALF_UP),
        fx_by_currency={
            currency: value.quantize(Decimal("0.01"), ROUND_HALF_UP)
            for currency, value in sorted(fx_by_currency.items())
        },
        total_change=total_change.quantize(Decimal("0.01"), ROUND_HALF_UP),
        dividends_net_base=dividends_net_base,
        complete=True,
    )


def weekly_results(db: Session, *, weeks: int = 20, as_of: date | None = None) -> WeeklyResultsReport:
    """Portfolio price/FX effects for the last ISO weeks (Monday start), newest first."""
    holdings = list(db.scalars(select(Portfolio).order_by(Portfolio.symbol)))
    return _weekly_results(db, holdings, weeks=weeks, as_of=as_of)


def ledger_weekly_results(
    db: Session, *, weeks: int = 20, as_of: date | None = None,
) -> WeeklyResultsReport:
    """Weekly price/FX performance across actual ledger trades, excluding flows."""
    ledger_events = list(db.scalars(
        select(PortfolioLedgerEvent).order_by(
            PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id,
        )
    ))
    events = [event for event in ledger_events if event.event_type in {"BUY", "SELL"}]
    quantities: dict[tuple[str, str], Decimal] = {}
    events_by_key: dict[tuple[str, str], list[PortfolioLedgerEvent]] = defaultdict(list)
    for event in events:
        if event.quantity is None or event.currency is None:
            continue
        key = (event.symbol, event.currency)
        delta = Decimal(event.quantity)
        quantities[key] = quantities.get(key, Decimal(0)) + (
            delta if event.event_type == "BUY" else -delta
        )
        events_by_key.setdefault(key, []).append(event)

    today = as_of or date.today()
    current_monday = _monday_on_or_before(today)
    week_starts = [current_monday - timedelta(weeks=index) for index in range(weeks)]
    window_start = _day_start(week_starts[-1] - timedelta(days=1))
    window_end = _day_start(week_starts[0] + timedelta(days=6))
    active_keys = {key for key, quantity in quantities.items() if quantity > 0}
    relevant_keys = active_keys | {
        key for key, items in events_by_key.items()
        if any(window_start < event.occurred_at <= window_end for event in items)
    }
    symbols = {symbol for symbol, _ in relevant_keys}
    instruments = {
        row.symbol: row for row in db.scalars(
            select(Instrument).where(Instrument.symbol.in_(symbols))
        )
    }
    currencies = set()
    for symbol, currency in relevant_keys:
        currencies.add(currency)
        currencies.update(
            item for item in instrument_currencies(instruments.get(symbol), currency)
            if item
        )
    auto_added = ensure_fx_pairs(db, currencies)
    db.flush()
    quotes = StoredQuotes(db)
    missing: set[str] = set()
    results: list[WeeklyResult] = []
    fx_currencies: set[str] = set()

    def add_segment(
        quantity: Decimal, previous: LedgerMark, current: LedgerMark,
    ) -> tuple[Decimal, Decimal, Decimal]:
        total = quantity * (
            current.price * current.rate_to_base
            - previous.price * previous.rate_to_base
        )
        price = quantity * (current.price - previous.price) * previous.rate_to_base
        return price, total - price, total

    for monday in week_starts:
        _, iso_week, _ = monday.isocalendar()
        item = WeeklyResult(week_label=f"W{iso_week:02d}", week_start=monday)
        start = _day_start(monday - timedelta(days=1))
        end = _day_start(monday + timedelta(days=6))
        price_effect = Decimal(0)
        fx_effect = Decimal(0)
        total_change = Decimal(0)
        fx_by_currency: dict[str, Decimal] = {}
        priced = 0
        incomplete = False
        candidates = {
            key for key in relevant_keys
            if sum(
                (Decimal(event.quantity) if event.event_type == "BUY"
                 else -Decimal(event.quantity))
                for event in events_by_key.get(key, ())
                if event.occurred_at <= start
            ) > 0 or any(
                start < event.occurred_at <= end
                for event in events_by_key.get(key, ())
            )
        }
        for key in candidates:
            symbol, fallback_currency = key
            instrument = instruments.get(symbol)
            history = events_by_key.get(key, ())
            quantity = sum(
                (Decimal(event.quantity) if event.event_type == "BUY"
                 else -Decimal(event.quantity))
                for event in history if event.occurred_at <= start
            )
            week_events = [
                event for event in history if start < event.occurred_at <= end
            ]
            previous = None
            if quantity > 0:
                state = _ledger_boundary_mark(
                    quotes, symbol, fallback_currency, instrument, start, missing,
                )
                if state is None:
                    item.unpriced_reasons.append(
                        f"{symbol}: missing price or FX at week start"
                    )
                    incomplete = True
                else:
                    previous, _ = state
            key_priced = False
            for event in week_events:
                mark = _ledger_trade_mark(quotes, event, instrument, missing)
                if mark is None:
                    item.unpriced_reasons.append(
                        f"{symbol}: missing FX at transaction time"
                    )
                    previous = None
                    incomplete = True
                elif quantity > 0:
                    if previous is None:
                        item.unpriced_reasons.append(
                            f"{symbol}: missing valuation before transaction"
                        )
                        incomplete = True
                    elif previous.currency != mark.currency:
                        item.unpriced_reasons.append(
                            f"{symbol}: valuation currency changed"
                        )
                        incomplete = True
                    else:
                        price, fx, total = add_segment(quantity, previous, mark)
                        price_effect += price
                        fx_effect += fx
                        total_change += total
                        key_priced = True
                        if mark.currency != "PLN":
                            fx_by_currency[mark.currency] = (
                                fx_by_currency.get(mark.currency, Decimal(0)) + fx
                            )
                            fx_currencies.add(mark.currency)
                if event.quantity is not None:
                    delta = Decimal(event.quantity)
                    if event.event_type == "BUY":
                        quantity += delta
                    elif delta <= quantity:
                        quantity -= delta
                    else:
                        item.unpriced_reasons.append(
                            f"{symbol}: ledger sale exceeds quantity at transaction"
                        )
                        quantity = Decimal(0)
                        incomplete = True
                previous = mark
            if quantity > 0:
                state = _ledger_boundary_mark(
                    quotes, symbol, fallback_currency, instrument, end, missing,
                )
                if state is None:
                    item.unpriced_reasons.append(
                        f"{symbol}: missing price or FX at week end"
                    )
                    incomplete = True
                else:
                    mark, quote_day = state
                    if quote_day < monday:
                        item.unpriced_reasons.append(
                            f"{symbol}: no quote within week ending {end.date().isoformat()}"
                        )
                        incomplete = True
                    elif previous is None or previous.currency != mark.currency:
                        item.unpriced_reasons.append(
                            f"{symbol}: missing compatible valuation at week end"
                        )
                        incomplete = True
                    else:
                        price, fx, total = add_segment(quantity, previous, mark)
                        price_effect += price
                        fx_effect += fx
                        total_change += total
                        key_priced = True
                        if mark.currency != "PLN":
                            fx_by_currency[mark.currency] = (
                                fx_by_currency.get(mark.currency, Decimal(0)) + fx
                            )
                            fx_currencies.add(mark.currency)
            if key_priced:
                priced += 1
            elif not any(reason.startswith(f"{symbol}:") for reason in item.unpriced_reasons):
                item.unpriced_reasons.append(f"{symbol}: no priced interval this week")
                incomplete = True
        if priced == 0:
            continue
        item.price_effect = price_effect
        item.fx_effect = fx_effect
        item.fx_by_currency = dict(sorted(fx_by_currency.items()))
        item.total_change = total_change
        item.status = "partial" if incomplete else "priced"
        if not incomplete:
            item.unpriced_reasons = []
        results.append(item)

    notowanie = None
    if symbols:
        notowanie = db.scalar(
            select(func.max(PriceHistory.fetched_at)).where(
                PriceHistory.symbol.in_(symbols)
            )
        )
    active_portfolio_total = _active_portfolio_total(
        ledger_events, instruments, quotes, today,
    )
    fx_currencies.update(active_portfolio_total.fx_by_currency)

    db.commit()
    return WeeklyResultsReport(
        notowanie=notowanie,
        weeks=results,
        fx_currencies=sorted(fx_currencies),
        missing_fx_pairs=sorted(missing),
        auto_added_fx_pairs=auto_added,
        active_portfolio_total=active_portfolio_total,
    )


def _weekly_results(
    db: Session,
    holdings: list[Portfolio],
    *,
    weeks: int,
    as_of: date | None,
) -> WeeklyResultsReport:
    """Price/FX effects for current quantities over ISO weeks, newest first."""
    instruments = {
        row.symbol: row for row in db.scalars(
            select(Instrument).where(Instrument.symbol.in_([h.symbol for h in holdings]))
        )
    }
    today = as_of or date.today()
    current_monday = _monday_on_or_before(today)
    week_starts = [current_monday - timedelta(weeks=index) for index in range(weeks)]
    currencies = set()
    for holding in holdings:
        currencies.update(instrument_currencies(instruments.get(holding.symbol), holding.currency))
    auto_added = ensure_fx_pairs(db, currencies)
    db.flush()
    quotes = StoredQuotes(db)
    missing: set[str] = set()
    results: list[WeeklyResult] = []
    fx_currencies: set[str] = set()
    for monday in week_starts:
        _, iso_week, _ = monday.isocalendar()
        item = WeeklyResult(week_label=f"W{iso_week:02d}", week_start=monday)
        # Compare Sunday end-of-week vs previous Sunday (as-of), using current quantities.
        end = _day_start(monday + timedelta(days=6))
        start = _day_start(monday - timedelta(days=1))
        if not holdings:
            continue
        price_effect = Decimal(0)
        fx_effect = Decimal(0)
        fx_by_currency: dict[str, Decimal] = {}
        total_change = Decimal(0)
        priced = 0
        for holding in holdings:
            instrument = instruments.get(holding.symbol)
            start_state = _holding_mark_to_market(
                quotes, holding, instrument, start, missing,
            )
            end_state = _holding_mark_to_market(
                quotes, holding, instrument, end, missing,
            )
            if start_state is None or end_state is None:
                item.unpriced_reasons.append(
                    f"{holding.symbol}: missing price or FX at week boundary"
                )
                continue
            p0, r0, v0, _, _ = start_state
            p1, r1, v1, currency, end_day = end_state
            # Skip carry-forward from before this week (incomplete / no new data).
            if end_day < monday:
                item.unpriced_reasons.append(
                    f"{holding.symbol}: no quote within week ending {end.date().isoformat()}"
                )
                continue
            quantity = Decimal(holding.quantity)
            position_price = quantity * (p1 - p0) * r0
            position_total = v1 - v0
            position_fx = position_total - position_price
            price_effect += position_price
            fx_effect += position_fx
            if currency != "PLN":
                fx_by_currency[currency] = (
                    fx_by_currency.get(currency, Decimal(0)) + position_fx
                )
                fx_currencies.add(currency)
            total_change += position_total
            priced += 1
        if priced == 0:
            item.unpriced_reasons = item.unpriced_reasons or [
                "No priced holdings for this week"
            ]
            # Skip weeks with no priced holdings — no data to show.
            continue
        item.price_effect = price_effect
        item.fx_effect = fx_effect
        item.fx_by_currency = dict(sorted(
            fx_by_currency.items(),
            key=lambda pair: (pair[0] == "?", pair[0]),
        ))
        item.total_change = total_change
        if priced < len(holdings):
            item.status = "partial"
        else:
            item.status = "priced"
            item.unpriced_reasons = []
        results.append(item)
    notowanie = None
    if holdings:
        notowanie = db.scalar(
            select(func.max(PriceHistory.fetched_at)).where(
                PriceHistory.symbol.in_([h.symbol for h in holdings])
            )
        )
    db.commit()
    return WeeklyResultsReport(
        notowanie=notowanie,
        weeks=results,
        fx_currencies=sorted(
            fx_currencies,
            key=lambda currency: (currency == "?", currency),
        ),
        missing_fx_pairs=sorted(missing),
        auto_added_fx_pairs=auto_added,
    )
