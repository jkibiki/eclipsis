"""Deterministic PLN valuations from stored quotes and current quantities."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Instrument, Portfolio, PriceHistory
from prices.fx import ensure_fx_pairs, instrument_currencies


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


class CurrencyReport(BaseModel):
    base_currency: str = "PLN"
    period: dict[str, datetime | None]
    positions: list[Position]
    by_currency: list[CurrencyAmounts]
    total: Amounts
    missing_fx_pairs: list[str]
    auto_added_fx_pairs: list[str]
    unpriced_reasons: list[dict]


def _observation(row: PriceHistory) -> dict:
    return {
        "symbol": row.symbol, "timestamp": row.timestamp,
        "fetched_at": row.fetched_at,
        "source": row.source, "currency": row.currency, "price": Decimal(row.price),
    }


class StoredQuotes:
    def __init__(self, db: Session):
        self.db = db
        self.cache = {}

    def at(self, symbol: str, timestamp: datetime) -> PriceHistory | None:
        key = (symbol, timestamp)
        if key not in self.cache:
            self.cache[key] = self.db.scalar(
                select(PriceHistory)
                .where(PriceHistory.symbol == symbol, PriceHistory.fetched_at <= timestamp)
                .order_by(
                    PriceHistory.fetched_at.desc(), PriceHistory.timestamp.desc(),
                    PriceHistory.source.asc(), PriceHistory.id.desc(),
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


def _report(db: Session, impact: bool) -> CurrencyReport:
    holdings = list(db.scalars(select(Portfolio).order_by(Portfolio.symbol)))
    instruments = {
        row.symbol: row for row in db.scalars(
            select(Instrument).where(Instrument.symbol.in_([h.symbol for h in holdings]))
        )
    }
    # FX snapshots cannot create spurious comparison windows during a refresh.
    times = list(db.scalars(
        select(PriceHistory.fetched_at)
        .where(PriceHistory.symbol.in_([h.symbol for h in holdings]))
        .distinct().order_by(PriceHistory.fetched_at.desc()).limit(2)
    ))
    end = times[0] if times else None
    start = times[1] if len(times) > 1 else None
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
            aggregate = aggregates.setdefault(currency, CurrencyAmounts(currency=currency))
            for field in amount_fields:
                value = getattr(position, field)
                setattr(aggregate, field, getattr(aggregate, field) + value)
                setattr(total, field, getattr(total, field) + value)
            break
    if not impact and total.value:
        for aggregate in aggregates.values():
            aggregate.share = aggregate.value / total.value
    db.commit()
    return CurrencyReport(
        period={"from": start if impact else None, "to": end},
        positions=positions, by_currency=[aggregates[c] for c in sorted(aggregates)],
        total=total, missing_fx_pairs=sorted(missing), auto_added_fx_pairs=auto_added,
        unpriced_reasons=[
            {"symbol": p.symbol, "reasons": p.unpriced_reasons}
            for p in positions if p.status == "unpriced"
        ],
    )


def fx_impact(db: Session) -> CurrencyReport:
    return _report(db, impact=True)


def currency_exposure(db: Session) -> CurrencyReport:
    return _report(db, impact=False)
