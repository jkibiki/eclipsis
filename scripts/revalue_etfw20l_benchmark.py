"""Revalue the synthetic ETFW20L liquidation using the WIG20 TR benchmark.

Dry-run by default; pass ``--commit`` to update the existing ledger event.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
import sys

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import Instrument, PortfolioLedgerEvent, PriceHistory, SessionLocal


SOURCE_ID = "etfw20l-liquidation-estimate-2021-05-05"
SOURCE_MARKER = f"eMakler source_id={SOURCE_ID}"
PURCHASE_UNIT_PRICE_PLN = Decimal("261.50")
WIG20TR_PURCHASE_CLOSE = Decimal("3707.17")
WIG20TR_LIQUIDATION_CLOSE = Decimal("3749.86")
LIQUIDATION_UNIT_PRICE_PLN = (
    PURCHASE_UNIT_PRICE_PLN * WIG20TR_LIQUIDATION_CLOSE / WIG20TR_PURCHASE_CLOSE
).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
LIQUIDATION_QUANTITY = Decimal("20")
ESTIMATED_GROSS_PLN = (
    LIQUIDATION_QUANTITY * LIQUIDATION_UNIT_PRICE_PLN
).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
BOUNDARY_INDEX_CLOSES = {
    date(2015, 12, 30): Decimal("3054.29"),
    date(2016, 12, 30): Decimal("3296.32"),
    date(2017, 12, 29): Decimal("4248.89"),
    date(2018, 12, 28): Decimal("4018.80"),
    date(2019, 12, 30): Decimal("3914.45"),
    date(2020, 12, 30): Decimal("3633.75"),
    date(2021, 5, 5): WIG20TR_LIQUIDATION_CLOSE,
}
BENCHMARK_PRICE_SOURCE = "benchmark_wig20tr"


def boundary_price(index_close: Decimal) -> Decimal:
    return (
        PURCHASE_UNIT_PRICE_PLN * index_close / WIG20TR_PURCHASE_CLOSE
    ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def revalue(db: Session, *, commit: bool) -> dict:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(728413902)"))
    try:
        candidates = list(db.scalars(
            select(PortfolioLedgerEvent).where(
                PortfolioLedgerEvent.symbol == "ETFW20L",
                PortfolioLedgerEvent.broker == "MBANK",
                PortfolioLedgerEvent.account_type == "STANDARD",
                PortfolioLedgerEvent.notes.like(f"{SOURCE_MARKER}%"),
            )
        ))
        if len(candidates) != 1:
            raise ValueError(f"Expected one synthetic ETFW20L sale, found {len(candidates)}")
        event = candidates[0]
        if event.event_type != "SELL" or Decimal(event.quantity) != LIQUIDATION_QUANTITY:
            raise ValueError("Synthetic ETFW20L liquidation has an unexpected event shape")

        changed = (
            Decimal(event.unit_price) != LIQUIDATION_UNIT_PRICE_PLN
            or event.currency != "PLN"
            or Decimal(event.fx_rate_to_base) != Decimal("1")
            or event.commission_currency != "PLN"
            or Decimal(event.commission_fx_rate_to_base or 0) != Decimal("1")
        )
        if changed:
            event.unit_price = LIQUIDATION_UNIT_PRICE_PLN
            event.currency = "PLN"
            event.fx_rate_to_base = Decimal("1")
            event.commission_currency = "PLN"
            event.commission_fx_rate_to_base = Decimal("1")
            event.notes = (
                f"{SOURCE_MARKER}; benchmark=WIG20TR; "
                "2015-07-02 close=3707.17; 2021-05-05 close=3749.86; "
                "source=BiznesRadar; user-approved estimate; "
                "supersedes final-NAV estimate"
            )
            db.flush()

        boundary_dates = set(BOUNDARY_INDEX_CLOSES)
        existing_quotes = {
            row.trading_date or row.timestamp.date(): row
            for row in db.scalars(
                select(PriceHistory).where(
                    PriceHistory.symbol == "ETFW20L",
                    PriceHistory.source == BENCHMARK_PRICE_SOURCE,
                    PriceHistory.trading_date.in_(boundary_dates),
                )
            )
        }
        expected_prices = {
            day: boundary_price(index_close)
            for day, index_close in BOUNDARY_INDEX_CLOSES.items()
        }
        for day, row in existing_quotes.items():
            if Decimal(row.price) != expected_prices[day] or row.currency != "PLN":
                raise ValueError(f"Existing benchmark quote differs from WIG20TR estimate: {day}")
        instrument_id = db.scalar(
            select(Instrument.id).where(Instrument.symbol == "ETFW20L")
        )
        new_quotes = [
            PriceHistory(
                symbol="ETFW20L",
                price=expected_prices[day],
                currency="PLN",
                timestamp=datetime.combine(day, time.min),
                trading_date=day,
                source=BENCHMARK_PRICE_SOURCE,
                instrument_id=instrument_id,
                adjusted=True,
            )
            for day in sorted(boundary_dates - set(existing_quotes))
        ]
        if new_quotes:
            db.add_all(new_quotes)
            db.flush()

        result = {
            "changed": changed,
            "symbol": event.symbol,
            "quantity": Decimal(event.quantity),
            "unit_price_pln": LIQUIDATION_UNIT_PRICE_PLN,
            "benchmark_return": (
                WIG20TR_LIQUIDATION_CLOSE / WIG20TR_PURCHASE_CLOSE - Decimal("1")
            ).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP),
            "estimated_gross_pln": ESTIMATED_GROSS_PLN,
            "boundary_quotes_added": len(new_quotes),
            "boundary_quotes_total": len(existing_quotes) + len(new_quotes),
            "index_source": "BiznesRadar WIG20TR historical close",
        }
        if commit:
            db.commit()
        else:
            db.rollback()
        return result
    except Exception:
        db.rollback()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", action="store_true", help="Persist the benchmark estimate")
    args = parser.parse_args(argv)
    try:
        with SessionLocal() as db:
            result = revalue(db, commit=args.commit)
    except (ValueError, SQLAlchemyError) as exc:
        print(f"Benchmark revaluation failed: {exc}", file=sys.stderr)
        return 1
    print("Committed" if args.commit else "Preview only; no database changes persisted.")
    for key, value in result.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())