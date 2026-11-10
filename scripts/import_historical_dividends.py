"""Import reconstructed eMakler dividend entitlements into the ledger.

Amounts are based on historical dividend schedules and eligible share counts.
Withholding tax is estimated at the STANDARD-account Polish rate of 19%.
Dry-run by default; pass ``--commit`` to persist the events.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
import sys

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import PortfolioLedgerEvent, SessionLocal
from schemas import LedgerDividendCreate
from services.portfolio_ledger import append_events


BROKER = "MBANK"
ACCOUNT_TYPE = "STANDARD"
SOURCE_PREFIX = "historical_dividend source_id="
TAX_RATE = Decimal("0.19")
CENT = Decimal("0.01")
ZERO = Decimal("0")


@dataclass(frozen=True)
class DividendEstimate:
    source_id: str
    symbol: str
    record_date: date
    payment_date: date
    eligible_shares: Decimal
    dividend_per_share: Decimal
    source: str = "BiznesRadar"
    description: str = "historical dividend entitlement reconstructed from transactions"

    @property
    def gross_amount(self) -> Decimal:
        return (self.eligible_shares * self.dividend_per_share).quantize(
            CENT, rounding=ROUND_HALF_UP,
        )

    @property
    def tax_amount(self) -> Decimal:
        return (self.gross_amount * TAX_RATE).quantize(CENT, rounding=ROUND_HALF_UP)


DIVIDENDS = (
    DividendEstimate(
        "ebp-2013-payout-2014-05-16", "EBP", date(2014, 4, 28),
        date(2014, 5, 16), Decimal("12"), Decimal("10.70"),
    ),
    DividendEstimate(
        "etfsp500-2022-07-08", "ETFSP500", date(2022, 7, 7),
        date(2022, 7, 8), Decimal("128"), Decimal("1.57244"),
        "StockAnalysis", "ETFSP500 cash distribution; historical payout table",
    ),
    DividendEstimate(
        "etfsp500-2022-12-09", "ETFSP500", date(2022, 12, 8),
        date(2022, 12, 9), Decimal("128"), Decimal("2.06517"),
        "StockAnalysis", "ETFSP500 cash distribution; historical payout table",
    ),
    DividendEstimate(
        "etfsp500-2023-12-15", "ETFSP500", date(2023, 12, 13),
        date(2023, 12, 15), Decimal("128"), Decimal("1.99305"),
        "StockAnalysis", "ETFSP500 cash distribution; historical payout table",
    ),
    DividendEstimate(
        "etfsp500-2024-12-13", "ETFSP500", date(2024, 12, 11),
        date(2024, 12, 13), Decimal("128"), Decimal("2.98033"),
        "StockAnalysis", "ETFSP500 cash distribution; historical payout table",
    ),
    DividendEstimate(
        "grupaa-zoty-2012-payout-2013-05-24", "GRUPAAZOTY",
        date(2013, 4, 17), date(2013, 5, 24), Decimal("80"), Decimal("1.50"),
    ),
    DividendEstimate("kruk-2014-payout-2015-07-24", "KRUK", date(2015, 6, 29), date(2015, 7, 24), Decimal("50"), Decimal("1.50")),
    DividendEstimate("kruk-2015-payout-2016-07-29", "KRUK", date(2016, 7, 6), date(2016, 7, 29), Decimal("50"), Decimal("2.00")),
    DividendEstimate("kruk-2016-payout-2017-07-05", "KRUK", date(2017, 6, 27), date(2017, 7, 5), Decimal("50"), Decimal("2.00")),
    DividendEstimate("kruk-2017-payout-2018-04-27", "KRUK", date(2018, 4, 23), date(2018, 4, 27), Decimal("50"), Decimal("5.00")),
    DividendEstimate("kruk-2018-payout-2019-07-10", "KRUK", date(2019, 6, 28), date(2019, 7, 10), Decimal("50"), Decimal("5.00")),
    DividendEstimate("kruk-2020-payout-2021-07-02", "KRUK", date(2021, 6, 22), date(2021, 7, 2), Decimal("49"), Decimal("11.00")),
    DividendEstimate("kruk-2021-payout-2022-04-28", "KRUK", date(2022, 4, 19), date(2022, 4, 28), Decimal("49"), Decimal("13.00")),
    DividendEstimate("kruk-2022-payout-2023-09-28", "KRUK", date(2023, 9, 5), date(2023, 9, 28), Decimal("49"), Decimal("15.00")),
    DividendEstimate("kruk-2023-payout-2024-05-20", "KRUK", date(2024, 5, 13), date(2024, 5, 20), Decimal("49"), Decimal("18.00")),
    DividendEstimate("lpp-2013-payout-2014-09-25", "LPP", date(2014, 9, 2), date(2014, 9, 25), Decimal("1"), Decimal("93.60")),
    DividendEstimate("modivo-2013-payout-2014-10-10", "MODIVO", date(2014, 9, 23), date(2014, 10, 10), Decimal("20"), Decimal("1.60")),
    DividendEstimate("orange-2012-payout-2013-07-11", "ORANGEPL", date(2013, 6, 24), date(2013, 7, 11), Decimal("400"), Decimal("0.50")),
    DividendEstimate("pekao-2012-payout-2013-07-08", "PEKAO", date(2013, 6, 18), date(2013, 7, 8), Decimal("31"), Decimal("8.39")),
    DividendEstimate("pkn-2012-payout-2013-08-13", "PKNORLEN", date(2013, 7, 23), date(2013, 8, 13), Decimal("60"), Decimal("1.50")),
    DividendEstimate("pkobp-2012-payout-2013-10-04", "PKOBP", date(2013, 9, 16), date(2013, 10, 4), Decimal("140"), Decimal("1.80")),
    DividendEstimate("pkobp-2017-payout-2018-08-22", "PKOBP", date(2018, 8, 6), date(2018, 8, 22), Decimal("120"), Decimal("0.55")),
    DividendEstimate("pkobp-2018-payout-2019-08-14", "PKOBP", date(2019, 7, 29), date(2019, 8, 14), Decimal("120"), Decimal("1.33")),
    DividendEstimate("pkobp-2021-payout-2022-08-23", "PKOBP", date(2022, 8, 2), date(2022, 8, 23), Decimal("120"), Decimal("1.83")),
    DividendEstimate("pkobp-2023-advance-2024-02-01", "PKOBP", date(2024, 1, 23), date(2024, 2, 1), Decimal("120"), Decimal("1.28")),
    DividendEstimate("pkobp-2023-final-2024-08-22", "PKOBP", date(2024, 8, 6), date(2024, 8, 22), Decimal("120"), Decimal("2.59")),
    DividendEstimate("pkobp-2024-payout-2025-08-14", "PKOBP", date(2025, 8, 1), date(2025, 8, 14), Decimal("124"), Decimal("5.48")),
    DividendEstimate("pkobp-2025-payout-2026-08-13", "PKOBP", date(2026, 8, 3), date(2026, 8, 13), Decimal("130"), Decimal("6.14")),
    DividendEstimate("pzu-2013-installment-2014-10-08", "PZU", date(2014, 9, 12), date(2014, 10, 8), Decimal("120"), Decimal("1.70"), "PZU/BiznesRadar", "2013 payout installment; official split-adjusted rate"),
    DividendEstimate("pzu-2013-installment-2015-01-15", "PZU", date(2014, 9, 12), date(2015, 1, 15), Decimal("120"), Decimal("1.70"), "PZU/BiznesRadar", "2013 payout installment; official split-adjusted rate"),
    DividendEstimate("pzu-2014-payout-2015-10-21", "PZU", date(2015, 9, 28), date(2015, 10, 21), Decimal("120"), Decimal("3.00")),
    DividendEstimate("pzu-2015-payout-2016-10-21", "PZU", date(2016, 9, 28), date(2016, 10, 21), Decimal("120"), Decimal("2.08")),
    DividendEstimate("pzu-2016-payout-2017-10-19", "PZU", date(2017, 9, 28), date(2017, 10, 19), Decimal("120"), Decimal("1.40")),
    DividendEstimate("pzu-2017-payout-2018-10-03", "PZU", date(2018, 9, 10), date(2018, 10, 3), Decimal("120"), Decimal("2.50")),
    DividendEstimate("pzu-2018-payout-2019-09-05", "PZU", date(2019, 8, 12), date(2019, 9, 5), Decimal("120"), Decimal("2.80")),
    DividendEstimate("pzu-2020-payout-2021-10-06", "PZU", date(2021, 9, 13), date(2021, 10, 6), Decimal("120"), Decimal("3.50")),
    DividendEstimate("pzu-2021-payout-2022-10-20", "PZU", date(2022, 9, 27), date(2022, 10, 20), Decimal("120"), Decimal("1.94")),
    DividendEstimate("pzu-2022-payout-2023-09-28", "PZU", date(2023, 9, 5), date(2023, 9, 28), Decimal("120"), Decimal("2.40")),
    DividendEstimate("pzu-2023-payout-2024-10-08", "PZU", date(2024, 9, 13), date(2024, 10, 8), Decimal("120"), Decimal("4.34")),
    DividendEstimate("pzu-2024-payout-2025-10-16", "PZU", date(2025, 9, 23), date(2025, 10, 16), Decimal("128"), Decimal("4.47")),
    DividendEstimate("pzu-2025-payout-2026-10-08", "PZU", date(2026, 9, 15), date(2026, 10, 8), Decimal("136"), Decimal("4.80")),
    DividendEstimate("wawel-2012-payout-2013-06-12", "WAWEL", date(2013, 5, 21), date(2013, 6, 12), Decimal("6"), Decimal("14.00")),
)


def build_dividend_events() -> list[LedgerDividendCreate]:
    events = []
    for entry in DIVIDENDS:
        events.append(LedgerDividendCreate(
            event_type="DIVIDEND",
            symbol=entry.symbol,
            broker=BROKER,
            account_type=ACCOUNT_TYPE,
            currency="PLN",
            fx_rate_to_base=Decimal("1"),
            commission_amount=ZERO,
            commission_currency="PLN",
            commission_fx_rate_to_base=Decimal("1"),
            gross_amount=entry.gross_amount,
            tax_amount=entry.tax_amount,
            occurred_at=datetime.combine(entry.payment_date, time(12)),
            notes=(
                f"{SOURCE_PREFIX}{entry.source_id}; record_date={entry.record_date.isoformat()}; "
                f"eligible_shares={entry.eligible_shares}; "
                f"dividend_per_share={entry.dividend_per_share} PLN; source={entry.source}; "
                "estimated from historical entitlement and payout schedule; "
                "withholding 19% estimated; broker cash statement unavailable"
                + (f"; {entry.description}" if entry.description else "")
            ),
        ))
    return events


def load_dividends(
    db: Session,
    events: list[LedgerDividendCreate],
    *,
    commit: bool,
) -> tuple[int, int]:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(728413902)"))
    try:
        trade_events = list(db.scalars(
            select(PortfolioLedgerEvent).where(
                PortfolioLedgerEvent.broker == BROKER,
                PortfolioLedgerEvent.account_type == ACCOUNT_TYPE,
                PortfolioLedgerEvent.event_type.in_(("BUY", "SELL")),
            ).order_by(PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id)
        ))
        for entry in DIVIDENDS:
            eligible = sum((
                Decimal(event.quantity or 0)
                * (1 if event.event_type == "BUY" else -1)
                for event in trade_events
                if event.symbol == entry.symbol
                and event.occurred_at.date() <= entry.record_date
            ), ZERO)
            if eligible != entry.eligible_shares:
                raise ValueError(
                    f"{entry.symbol} record date {entry.record_date}: "
                    f"expected {entry.eligible_shares} eligible shares, ledger has {eligible}"
                )

        existing_notes = db.scalars(
            select(PortfolioLedgerEvent.notes).where(
                PortfolioLedgerEvent.notes.like(f"{SOURCE_PREFIX}%"),
            )
        )
        existing_ids = {
            note[len(SOURCE_PREFIX):].split(";", 1)[0]
            for note in existing_notes
            if note and note.startswith(SOURCE_PREFIX)
        }
        pending = [
            event for event in events
            if event.notes and event.notes.startswith(SOURCE_PREFIX)
            and event.notes[len(SOURCE_PREFIX):].split(";", 1)[0] not in existing_ids
        ]
        if pending:
            inserted = append_events(db, pending)
            for event in inserted:
                event.tax_source = "estimated_from_gross"
        if commit:
            db.commit()
        else:
            db.rollback()
        return len(pending), len(events) - len(pending)
    except Exception:
        db.rollback()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", action="store_true", help="Persist reconstructed dividends")
    args = parser.parse_args(argv)
    events = build_dividend_events()
    try:
        with SessionLocal() as db:
            imported, skipped = load_dividends(db, events, commit=args.commit)
    except (ValueError, SQLAlchemyError) as exc:
        print(f"Dividend import failed: {exc}", file=sys.stderr)
        return 1
    gross = sum((entry.gross_amount for entry in DIVIDENDS), ZERO)
    tax = sum((entry.tax_amount for entry in DIVIDENDS), ZERO)
    print("Committed" if args.commit else "Preview only; no database rows persisted.")
    print(f"candidate_events: {len(events)}")
    print(f"new_events: {imported}")
    print(f"already_imported: {skipped}")
    print(f"estimated_gross_pln: {gross}")
    print(f"estimated_tax_pln: {tax}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())