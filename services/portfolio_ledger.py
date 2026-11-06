"""Deterministic projections for the parallel portfolio ledger."""

from collections import defaultdict, deque
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import Iterable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from models import PortfolioLedgerEvent
from prices.service import get_base_currency
from schemas import LedgerDividendCreate, LedgerEventCreate, LedgerPosition, LedgerSummaryResponse

CENT = Decimal("0.01")
ZERO = Decimal("0")


def _resolve_rate(currency: str, rate: Decimal | None, event_currency: str, event_rate: Decimal) -> Decimal:
    if currency == get_base_currency():
        if rate is not None and rate != 1:
            raise ValueError("Base currency requires fx_rate_to_base = 1")
        return Decimal("1")
    if rate is not None:
        return rate
    if currency == event_currency:
        return event_rate
    raise ValueError(f"Explicit FX rate to base is required for fee currency {currency}")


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
        values = payload.model_dump(exclude={
            "fx_rate_to_base", "net_amount", "commission_amount",
        })
        values["fee_amount"] = payload.commission_amount
        values["commission_currency"] = payload.commission_currency or payload.currency
        values["commission_fx_rate_to_base"] = _resolve_rate(
            values["commission_currency"], payload.commission_fx_rate_to_base,
            payload.currency, rate,
        )
        if payload.fx_fee_amount > 0 or payload.fx_fee_currency is not None:
            if payload.fx_fee_currency is None:
                raise ValueError("fx_fee_currency is required for a conversion fee")
            values["fx_fee_rate_to_base"] = _resolve_rate(
                payload.fx_fee_currency, payload.fx_fee_rate_to_base, payload.currency, rate,
            )
        elif payload.fx_fee_rate_to_base is not None:
            raise ValueError("fx_fee_rate_to_base requires fx_fee_currency")
        values["tax_source"] = "reported"
        values["tax_amount"] = (
            (payload.tax_amount or ZERO) if isinstance(payload, LedgerDividendCreate) else ZERO
        )
        if isinstance(payload, LedgerDividendCreate) and payload.net_amount is not None:
            withholding = (
                payload.withholding_rate if payload.withholding_rate is not None
                else (ZERO if payload.account_type == "IKE" else Decimal("0.19"))
            )
            gross = (payload.net_amount / (1 - withholding)).quantize(CENT, ROUND_HALF_UP)
            if gross >= Decimal("1e16"):
                raise ValueError("Reconstructed gross dividend exceeds ledger amount range")
            values["gross_amount"] = gross
            values["tax_amount"] = gross - payload.net_amount
            values["withholding_rate"] = withholding
            values["tax_source"] = "estimated_from_net"
        events.append(PortfolioLedgerEvent(**values, fx_rate_to_base=rate))
    db.add_all(events)
    db.flush()
    summarize_ledger(db.scalars(select(PortfolioLedgerEvent)))
    return events


def summarize_ledger(events: Iterable[PortfolioLedgerEvent]) -> LedgerSummaryResponse:
    """Rebuild quantities and FIFO realized results from immutable events."""
    with localcontext() as context:
        context.prec = 64
        return _summarize_ledger(events)


def _summarize_ledger(events: Iterable[PortfolioLedgerEvent]) -> LedgerSummaryResponse:
    grouped = defaultdict(list)
    for event in events:
        grouped[(event.symbol, event.broker or "", event.account_type or "")].append(event)

    positions = []
    for (symbol, broker, account_type), symbol_events in sorted(grouped.items()):
        lots: deque[list[Decimal]] = deque()
        realized = dividends = commissions = fx_fees = taxes = ZERO
        currency = symbol_events[0].currency

        for event in sorted(symbol_events, key=lambda item: (item.occurred_at, item.id)):
            rate = Decimal(event.fx_rate_to_base)
            commission_base = Decimal(event.fee_amount) * Decimal(
                event.commission_fx_rate_to_base or rate
            )
            conversion_base = Decimal(event.fx_fee_amount) * Decimal(
                event.fx_fee_rate_to_base or rate
            )
            fee_base = commission_base + conversion_base
            tax_base = Decimal(event.tax_amount) * rate
            commissions += commission_base
            fx_fees += conversion_base
            taxes += tax_base

            if event.event_type == "BUY":
                quantity = Decimal(event.quantity)
                total_cost = quantity * Decimal(event.unit_price) * rate + fee_base + tax_base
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
                        f"Ledger history oversells {symbol} at {broker or 'unassigned'} "
                        f"({account_type or 'unassigned'}) by {remaining} units"
                    )
                proceeds = quantity * Decimal(event.unit_price) * rate - fee_base - tax_base
                realized += proceeds - cost
            elif event.event_type == "DIVIDEND":
                dividends += Decimal(event.gross_amount) * rate - tax_base - fee_base
            else:
                raise ValueError(f"Unsupported ledger event type: {event.event_type}")

        positions.append(
            LedgerPosition(
                symbol=symbol,
                broker=broker or None,
                account_type=account_type or None,
                currency=currency,
                quantity=sum((lot[0] for lot in lots), ZERO),
                cost_basis_base=sum((lot[1] for lot in lots), ZERO).quantize(
                    CENT, ROUND_HALF_UP
                ),
                realized_gain_base=realized.quantize(CENT, ROUND_HALF_UP),
                dividends_net_base=dividends.quantize(CENT, ROUND_HALF_UP),
                fees_base=(commissions + fx_fees).quantize(CENT, ROUND_HALF_UP),
                commissions_base=commissions.quantize(CENT, ROUND_HALF_UP),
                fx_fees_base=fx_fees.quantize(CENT, ROUND_HALF_UP),
                taxes_base=taxes.quantize(CENT, ROUND_HALF_UP),
            )
        )

    return LedgerSummaryResponse(
        base_currency=get_base_currency(),
        as_of=datetime.now(timezone.utc),
        positions=positions,
    )
