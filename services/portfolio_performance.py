"""Ledger-backed portfolio valuations and money-weighted returns."""

from collections import defaultdict, deque
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import math

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Instrument, PortfolioAnnualTax, PortfolioLedgerEvent
from prices.fx import ensure_fx_pairs
from prices.service import get_base_currency
from services.fx_reports import StoredQuotes
from services.time_display import warsaw_today

ZERO = Decimal("0")
CENT = Decimal("0.01")


def _quantity_at(events: list[PortfolioLedgerEvent], at: datetime) -> dict[str, Decimal]:
    quantities: dict[str, Decimal] = defaultdict(Decimal)
    for event in events:
        if event.event_type not in {"BUY", "SELL"} or event.occurred_at > at:
            continue
        quantity = Decimal(event.quantity or 0)
        quantities[event.symbol] += quantity if event.event_type == "BUY" else -quantity
    return {symbol: quantity for symbol, quantity in quantities.items() if quantity > ZERO}


def _value_at(
    db: Session,
    events: list[PortfolioLedgerEvent],
    at: datetime,
    quotes: StoredQuotes,
    missing: set[str],
) -> tuple[Decimal, bool]:
    quantities = _quantity_at(events, at)
    if not quantities:
        return ZERO, True
    instruments = {
        row.symbol: row for row in db.scalars(
            select(Instrument).where(Instrument.symbol.in_(quantities))
        )
    }
    fallback_currency = {}
    for event in events:
        fallback_currency.setdefault(event.symbol, event.currency)

    total = ZERO
    complete = True
    for symbol, quantity in quantities.items():
        instrument = instruments.get(symbol)
        row = quotes.at(symbol, at)
        if row is None or Decimal(row.price) < ZERO:
            complete = False
            missing.add(symbol)
            continue
        currency = (
            row.currency or (instrument.currency if instrument else None)
            or fallback_currency.get(symbol, get_base_currency())
        )
        rate, _, missing_pairs = quotes.rate(currency, at)
        missing.update(missing_pairs)
        if rate is None:
            complete = False
            continue
        total += quantity * Decimal(row.price) * rate
    return total, complete


def _event_cashflow_base(event: PortfolioLedgerEvent) -> Decimal:
    rate = Decimal(event.fx_rate_to_base or 1)
    fee = _event_fees_base(event)
    tax = Decimal(event.tax_amount or 0) * rate
    if event.event_type == "DIVIDEND":
        return Decimal(event.gross_amount or 0) * rate - tax - fee
    notional = Decimal(event.quantity or 0) * Decimal(event.unit_price or 0) * rate
    if event.event_type == "BUY":
        return -(notional + fee + tax)
    if event.event_type == "SELL":
        return notional - fee - tax
    raise ValueError(f"Unsupported ledger event type: {event.event_type}")


def _event_fees_base(event: PortfolioLedgerEvent) -> Decimal:
    rate = Decimal(event.fx_rate_to_base or 1)
    commission = Decimal(event.fee_amount or 0) * Decimal(
        event.commission_fx_rate_to_base or rate
    )
    conversion_fee = Decimal(event.fx_fee_amount or 0) * Decimal(
        event.fx_fee_rate_to_base or rate
    )
    return commission + conversion_fee


def _xirr(flows: list[tuple[date, Decimal]]) -> Decimal | None:
    flows = [(day, amount) for day, amount in flows if amount]
    if not flows or not any(amount < 0 for _, amount in flows) or not any(
        amount > 0 for _, amount in flows
    ):
        return None
    origin = min(day for day, _ in flows)
    years = [(day - origin).days / 365.0 for day, _ in flows]

    def npv(log_growth: float) -> float:
        return math.fsum(
            float(amount) * math.exp(-log_growth * year)
            for (_, amount), year in zip(flows, years)
        )

    low, high = -20.0, 20.0
    low_value, high_value = npv(low), npv(high)
    if (
        not math.isfinite(low_value) or not math.isfinite(high_value)
        or low_value * high_value > 0
    ):
        return None
    for _ in range(160):
        middle = (low + high) / 2
        value = npv(middle)
        if abs(value) < 1e-8:
            low = high = middle
            break
        if (value > 0) == (low_value > 0):
            low, low_value = middle, value
        else:
            high, high_value = middle, value
    rate = math.expm1((low + high) / 2)
    return Decimal(str(rate)) if math.isfinite(rate) else None


def _realized_by_year(events: list[PortfolioLedgerEvent]) -> dict[int, Decimal]:
    lots: dict[tuple[str, str, str], deque[list[Decimal]]] = defaultdict(deque)
    result: dict[int, Decimal] = defaultdict(Decimal)
    for event in events:
        if event.event_type not in {"BUY", "SELL"}:
            continue
        key = (event.symbol, event.broker or "", event.account_type or "")
        rate = Decimal(event.fx_rate_to_base or 1)
        fee = _event_fees_base(event)
        tax = Decimal(event.tax_amount or 0) * rate
        quantity = Decimal(event.quantity or 0)
        if event.event_type == "BUY":
            lots[key].append([
                quantity,
                quantity * Decimal(event.unit_price or 0) * rate + fee + tax,
            ])
            continue
        remaining, cost = quantity, ZERO
        while remaining > ZERO and lots[key]:
            lot = lots[key][0]
            consumed = min(remaining, lot[0])
            allocated = lot[1] * consumed / lot[0]
            lot[0] -= consumed
            lot[1] -= allocated
            remaining -= consumed
            cost += allocated
            if lot[0] == ZERO:
                lots[key].popleft()
        if remaining > ZERO:
            raise ValueError(f"Ledger history oversells {event.symbol} by {remaining}")
        proceeds = quantity * Decimal(event.unit_price or 0) * rate - fee - tax
        result[event.occurred_at.year] += proceeds - cost
    return dict(result)


def _period_report(
    db: Session,
    events: list[PortfolioLedgerEvent],
    start: date,
    end: date,
    label: str,
    quotes: StoredQuotes,
) -> dict:
    start_at = datetime.combine(start, time.min)
    end_at = datetime.combine(end + timedelta(days=1), time.min) - timedelta(microseconds=1)
    missing: set[str] = set()
    initial, initial_complete = _value_at(
        db, events, start_at - timedelta(microseconds=1), quotes, missing,
    )
    final, final_complete = _value_at(db, events, end_at, quotes, missing)
    period_events = [
        event for event in events
        if start_at <= event.occurred_at <= end_at
    ]
    buys = sum(
        (-_event_cashflow_base(event) for event in period_events if event.event_type == "BUY"),
        ZERO,
    )
    sells = sum(
        (_event_cashflow_base(event) for event in period_events if event.event_type == "SELL"),
        ZERO,
    )
    fees = sum((_event_fees_base(event) for event in period_events), ZERO)
    net = None
    if initial_complete and final_complete:
        net = final - initial + sum(
            (_event_cashflow_base(event) for event in period_events), ZERO,
        )

    dated_flows = [(start, -initial)]
    dated_flows.extend(
        (event.occurred_at.date(), _event_cashflow_base(event))
        for event in period_events
    )
    if final_complete:
        dated_flows.append((end, final))

    return {
        "label": label,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "value_start": initial if initial_complete else None,
        "value_end": final if final_complete else None,
        "deposits": buys,
        "withdrawals": sells,
        "fees": fees,
        "net_result": net,
        "xirr": _xirr(dated_flows) if initial_complete and final_complete else None,
        "complete": initial_complete and final_complete,
        "missing_prices_or_fx": sorted(missing),
    }


def portfolio_performance(db: Session, *, as_of: date | None = None) -> dict:
    """Return rolling 365-day and calendar-year ledger performance, newest first."""
    today = as_of or warsaw_today()
    events = list(db.scalars(select(PortfolioLedgerEvent).order_by(
        PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id,
    )))
    currencies = {event.currency for event in events}
    currencies.update(
        instrument.currency for instrument in db.scalars(select(Instrument))
        if instrument.symbol in {event.symbol for event in events}
    )
    ensure_fx_pairs(db, currencies)
    db.flush()
    quotes = StoredQuotes(db)
    rolling = _period_report(
        db, events, today - timedelta(days=365), today, "365 dni", quotes,
    )
    activity_years = (
        {event.occurred_at.year for event in events}
        | {tax.tax_year for tax in db.scalars(select(PortfolioAnnualTax))}
    )
    first_year = min(activity_years, default=today.year)
    years = list(range(today.year, first_year - 1, -1))
    overall = _period_report(
        db, events, date(first_year, 1, 1), today, "ALL", quotes,
    )
    realized = _realized_by_year(events)
    paid = {
        row.tax_year: Decimal(row.amount)
        for row in db.scalars(select(PortfolioAnnualTax))
    }
    annual = []
    for year in years:
        report = _period_report(
            db, events, date(year, 1, 1),
            today if year == today.year else date(year, 12, 31),
            f"{year} YTD" if year == today.year else str(year), quotes,
        )
        income = realized.get(year, ZERO)
        due = max(income, ZERO) * Decimal("0.19")
        tax_paid = paid.get(year, ZERO)
        report.update({
            "realized_income": income,
            "tax_due": due.quantize(CENT),
            "tax_paid": tax_paid,
            "tax_remaining": max(due - tax_paid, ZERO).quantize(CENT),
        })
        annual.append(report)

    db.commit()
    return {
        "base_currency": get_base_currency(),
        "as_of": today.isoformat(),
        "rolling_365_days": rolling,
        "overall": overall,
        "annual": annual,
    }
