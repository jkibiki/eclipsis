"""Deterministic projections for the parallel portfolio ledger."""

from collections import defaultdict, deque
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from models import PortfolioLedgerEvent
from prices.service import get_base_currency
from schemas import LedgerEventCreate, LedgerPosition, LedgerSummaryResponse

CENT = Decimal("0.01")
ZERO = Decimal("0")


def append_events(
    db: Session, payloads: list[LedgerEventCreate], *, require_empty: bool = False,
) -> list[PortfolioLedgerEvent]:
    """Validate and flush a complete batch; the caller owns commit/rollback."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(728413902)"))
    if require_empty and db.scalar(select(PortfolioLedgerEvent.id).limit(1)) is not None:
        raise ValueError("Initial load requires an empty ledger; no rows were imported")
    events = []
    for payload in payloads:
        rate = payload.fx_rate_to_base
        if payload.currency == get_base_currency():
            if rate is not None and rate != 1:
                raise ValueError("Base currency requires fx_rate_to_base = 1")
            rate = Decimal("1")
        elif rate is None:
            raise ValueError(
                f"fx_rate_to_base is required when currency is not {get_base_currency()}"
            )
        events.append(PortfolioLedgerEvent(
            **payload.model_dump(exclude={"fx_rate_to_base"}),
            fx_rate_to_base=rate,
        ))
    db.add_all(events)
    db.flush()
    summarize_ledger(db.scalars(select(PortfolioLedgerEvent)))
    return events


def summarize_ledger(events: Iterable[PortfolioLedgerEvent]) -> LedgerSummaryResponse:
    """Rebuild quantities and FIFO realized results from immutable events."""
    grouped = defaultdict(list)
    for event in events:
        grouped[event.symbol].append(event)

    positions = []
    for symbol, symbol_events in sorted(grouped.items()):
        lots: deque[list[Decimal]] = deque()
        realized = dividends = fees = taxes = ZERO
        currency = symbol_events[0].currency

        for event in sorted(symbol_events, key=lambda item: (item.occurred_at, item.id)):
            rate = Decimal(event.fx_rate_to_base)
            fee_base = Decimal(event.fee_amount) * rate
            tax_base = Decimal(event.tax_amount) * rate
            fees += fee_base
            taxes += tax_base

            if event.event_type == "BUY":
                quantity = Decimal(event.quantity)
                total_cost = (
                    quantity * Decimal(event.unit_price) + Decimal(event.fee_amount)
                    + Decimal(event.tax_amount)
                ) * rate
                lots.append([quantity, total_cost])
            elif event.event_type == "SELL":
                quantity = Decimal(event.quantity)
                remaining = quantity
                cost = ZERO
                while remaining > ZERO and lots:
                    lot = lots[0]
                    consumed = min(remaining, lot[0])
                    allocated_cost = lot[1] * consumed / lot[0]
                    lot[0] -= consumed
                    lot[1] -= allocated_cost
                    remaining -= consumed
                    cost += allocated_cost
                    if lot[0] == ZERO:
                        lots.popleft()
                if remaining > ZERO:
                    raise ValueError(
                        f"Ledger history oversells {symbol} by {remaining} units"
                    )
                proceeds = (
                    quantity * Decimal(event.unit_price)
                    - Decimal(event.fee_amount) - Decimal(event.tax_amount)
                ) * rate
                realized += proceeds - cost
            elif event.event_type == "DIVIDEND":
                dividends += (
                    Decimal(event.gross_amount) - Decimal(event.fee_amount)
                    - Decimal(event.tax_amount)
                ) * rate
            else:
                raise ValueError(f"Unsupported ledger event type: {event.event_type}")

        positions.append(
            LedgerPosition(
                symbol=symbol,
                currency=currency,
                quantity=sum((lot[0] for lot in lots), ZERO),
                cost_basis_base=sum((lot[1] for lot in lots), ZERO).quantize(
                    CENT, ROUND_HALF_UP
                ),
                realized_gain_base=realized.quantize(CENT, ROUND_HALF_UP),
                dividends_net_base=dividends.quantize(CENT, ROUND_HALF_UP),
                fees_base=fees.quantize(CENT, ROUND_HALF_UP),
                taxes_base=taxes.quantize(CENT, ROUND_HALF_UP),
            )
        )

    return LedgerSummaryResponse(
        base_currency=get_base_currency(),
        as_of=datetime.now(timezone.utc),
        positions=positions,
    )
