"""Ledger-backed portfolio valuations and money-weighted returns."""

from collections import defaultdict, deque
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import math

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Instrument, PortfolioAnnualTax, PortfolioCashFlow, PortfolioLedgerEvent
from prices.fx import ensure_fx_pairs, instrument_currencies
from prices.service import get_base_currency
from services.fx_reports import StoredQuotes
from services.time_display import warsaw_today

ZERO = Decimal("0")
CENT = Decimal("0.01")


def _cash_deltas(event: PortfolioLedgerEvent) -> dict[str, Decimal]:
    fee_currency = event.commission_currency or event.currency
    commission = Decimal(event.fee_amount or 0)
    conversion_currency = event.fx_fee_currency
    conversion_fee = Decimal(event.fx_fee_amount or 0)
    deltas: dict[str, Decimal] = defaultdict(Decimal)
    quantity = Decimal(event.quantity or 0)
    price = Decimal(event.unit_price or 0)
    tax = Decimal(event.tax_amount or 0)

    if event.event_type == "BUY":
        deltas[event.currency] -= quantity * price + tax
    elif event.event_type == "SELL":
        deltas[event.currency] += quantity * price - tax
    elif event.event_type == "DIVIDEND":
        deltas[event.currency] += Decimal(event.gross_amount or 0) - tax

    if fee_currency == event.currency:
        deltas[event.currency] -= commission
    else:
        deltas[fee_currency] -= commission
    if conversion_currency:
        deltas[conversion_currency] -= conversion_fee
    return {currency: amount for currency, amount in deltas.items() if amount}


def cash_balances(
    db: Session, *, at: datetime | None = None,
) -> dict[tuple[str, str, str], Decimal]:
    """Reconstruct cash balances by broker, account type, and currency."""
    balances: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    flows = list(db.scalars(select(PortfolioCashFlow).order_by(
        PortfolioCashFlow.occurred_at, PortfolioCashFlow.id,
    )))
    for flow in flows:
        if at is not None and flow.occurred_at > at:
            continue
        amount = Decimal(flow.amount)
        if flow.direction != "DEPOSIT":
            amount = -amount
        balances[(flow.broker, flow.account_type, flow.currency)] += amount

    events = list(db.scalars(select(PortfolioLedgerEvent).order_by(
        PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id,
    )))
    for event in events:
        if at is not None and event.occurred_at > at:
            continue
        key_prefix = (event.broker or "", event.account_type or "")
        for currency, amount in _cash_deltas(event).items():
            balances[(*key_prefix, currency)] += amount
    return dict(balances)


def _cash_base_value(
    balances: dict[tuple[str, str, str], Decimal],
    quotes: StoredQuotes,
    at: datetime,
    missing: set[str],
) -> Decimal | None:
    total = ZERO
    for (_, _, currency), amount in balances.items():
        if amount == ZERO:
            continue
        rate, _, missing_pairs = quotes.rate(currency, at)
        missing.update(missing_pairs)
        if rate is None:
            return None
        total += amount * rate
    return total


def _positions_at(
    events: list[PortfolioLedgerEvent], at: datetime,
) -> dict[tuple[str, str, str], Decimal]:
    quantities: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for event in events:
        if event.event_type not in {"BUY", "SELL"} or event.occurred_at > at:
            continue
        key = (event.symbol, event.broker or "", event.account_type or "")
        quantity = Decimal(event.quantity or 0)
        quantities[key] += quantity if event.event_type == "BUY" else -quantity
    return {key: quantity for key, quantity in quantities.items() if quantity > ZERO}


def _holdings_base_value(
    db: Session,
    events: list[PortfolioLedgerEvent],
    at: datetime,
    quotes: StoredQuotes,
    missing: set[str],
) -> tuple[Decimal, bool]:
    positions = _positions_at(events, at)
    if not positions:
        return ZERO, True
    symbols = {symbol for symbol, _, _ in positions}
    instruments = {
        row.symbol: row for row in db.scalars(
            select(Instrument).where(Instrument.symbol.in_(symbols))
        )
    }
    value = ZERO
    complete = True
    for (symbol, _, _), quantity in positions.items():
        instrument = instruments.get(symbol)
        row = quotes.at(symbol, at)
        if row is None or Decimal(row.price) < ZERO:
            complete = False
            continue
        quote_currency = (
            row.currency or (instrument.currency if instrument else None)
            or next(
                (event.currency for event in events if event.symbol == symbol),
                get_base_currency(),
            )
        )
        rate, _, pairs = quotes.rate(quote_currency, at)
        missing.update(pairs)
        if rate is None:
            complete = False
            continue
        value += quantity * Decimal(row.price) * rate
    return value, complete


def _portfolio_value(
    db: Session,
    events: list[PortfolioLedgerEvent],
    at: datetime,
    quotes: StoredQuotes,
    missing: set[str],
) -> tuple[Decimal | None, Decimal | None, Decimal, bool]:
    holdings, holdings_complete = _holdings_base_value(db, events, at, quotes, missing)
    balances = cash_balances(db, at=at)
    cash = _cash_base_value(balances, quotes, at, missing)
    if not holdings_complete or cash is None:
        return None, None, holdings, False
    return holdings + cash, cash, holdings, True


def _xirr(flows: list[tuple[date, Decimal]]) -> Decimal | None:
    flows = [(day, amount) for day, amount in flows if amount]
    if not flows or not any(amount < 0 for _, amount in flows) or not any(
        amount > 0 for _, amount in flows
    ):
        return None
    origin = min(day for day, _ in flows)
    years = [(day - origin).days / 365.0 for day, _ in flows]

    def npv(log_growth: float) -> float:
        terms = [
            float(amount) * math.exp(-log_growth * year)
            for (_, amount), year in zip(flows, years)
        ]
        return math.fsum(terms)

    low, high = -20.0, 20.0
    low_value, high_value = npv(low), npv(high)
    if not math.isfinite(low_value) or not math.isfinite(high_value) or low_value * high_value > 0:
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
        fee = Decimal(event.fee_amount or 0) * Decimal(
            event.commission_fx_rate_to_base or rate
        )
        fee += Decimal(event.fx_fee_amount or 0) * Decimal(
            event.fx_fee_rate_to_base or rate
        )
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
    flows: list[PortfolioCashFlow],
    start: date,
    end: date,
    label: str,
    quotes: StoredQuotes,
) -> dict:
    start_at = datetime.combine(start, time.min)
    end_at = datetime.combine(end + timedelta(days=1), time.min) - timedelta(microseconds=1)
    missing: set[str] = set()
    initial, _, _, initial_complete = _portfolio_value(
        db, events, start_at - timedelta(microseconds=1), quotes, missing,
    )
    final, cash_end, holdings_end, final_complete = _portfolio_value(
        db, events, end_at, quotes, missing,
    )
    period_flows = [
        flow for flow in flows
        if start_at <= flow.occurred_at <= end_at
        and flow.direction in {"DEPOSIT", "WITHDRAWAL"}
    ]
    deposits = sum(
        (Decimal(flow.amount) * Decimal(flow.fx_rate_to_base) for flow in period_flows
         if flow.direction == "DEPOSIT"),
        ZERO,
    )
    withdrawals = sum(
        (Decimal(flow.amount) * Decimal(flow.fx_rate_to_base) for flow in period_flows
         if flow.direction == "WITHDRAWAL"),
        ZERO,
    )
    net = final - initial - deposits + withdrawals if (
        initial_complete and final_complete and initial is not None and final is not None
    ) else None
    dated_flows = [(start, -(initial or ZERO))]
    dated_flows.extend(
        (
            flow.occurred_at.date(),
            -(Decimal(flow.amount) * Decimal(flow.fx_rate_to_base))
            if flow.direction == "DEPOSIT"
            else Decimal(flow.amount) * Decimal(flow.fx_rate_to_base),
        )
        for flow in period_flows
    )
    if final is not None:
        dated_flows.append((end, final))
    return {
        "label": label,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "value_start": initial,
        "value_end": final,
        "cash_value_end": cash_end,
        "holdings_value_end": holdings_end,
        "deposits": deposits,
        "withdrawals": withdrawals,
        "net_result": net,
        "xirr": _xirr(dated_flows) if initial_complete and final_complete else None,
        "complete": initial_complete and final_complete,
        "missing_prices_or_fx": sorted(missing),
    }


def portfolio_performance(db: Session, *, as_of: date | None = None) -> dict:
    """Return rolling 365-day and calendar-year reports, newest year first."""
    today = as_of or warsaw_today()
    start_365 = today - timedelta(days=365)
    events = list(db.scalars(select(PortfolioLedgerEvent).order_by(
        PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id,
    )))
    flows = list(db.scalars(select(PortfolioCashFlow).order_by(
        PortfolioCashFlow.occurred_at, PortfolioCashFlow.id,
    )))
    currencies = {
        item.currency for item in flows
    } | {
        item.currency for item in events
    } | {
        row.currency for row in db.scalars(select(Instrument))
        if row.symbol in {event.symbol for event in events}
    }
    ensure_fx_pairs(db, currencies)
    db.flush()
    quotes = StoredQuotes(db)
    rolling = _period_report(db, events, flows, start_365, today, "365 dni", quotes)

    activity_years = (
        {event.occurred_at.year for event in events}
        | {flow.occurred_at.year for flow in flows}
        | {tax.tax_year for tax in db.scalars(select(PortfolioAnnualTax))}
    )
    first_year = min(activity_years, default=today.year)
    years = list(range(today.year, first_year - 1, -1))
    realized = _realized_by_year(events)
    paid = {
        row.tax_year: Decimal(row.amount)
        for row in db.scalars(select(PortfolioAnnualTax))
    }
    tax_payments: dict[int, Decimal] = defaultdict(Decimal)
    for flow in flows:
        if flow.direction == "TAX_PAYMENT" and flow.tax_year is not None:
            tax_payments[flow.tax_year] += (
                Decimal(flow.amount) * Decimal(flow.fx_rate_to_base)
            )
    paid.update(tax_payments)
    annual = []
    for year in years:
        year_start = date(year, 1, 1)
        year_end = today if year == today.year else date(year, 12, 31)
        report = _period_report(
            db, events, flows, year_start, year_end,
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
        "annual": annual,
    }


def add_cash_flow(db: Session, payload) -> PortfolioCashFlow:
    flow = PortfolioCashFlow(**payload.model_dump())
    db.add(flow)
    db.flush()
    return flow
