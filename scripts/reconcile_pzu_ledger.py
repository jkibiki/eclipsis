"""Reconcile the PZU 1:10 split and the 2026 mBank-to-Bossa transfer.

Dry-run by default. The split correction rescales imported pre-split trades
without changing their notional values or commissions.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import sys

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import PortfolioLedgerEvent, SessionLocal
from schemas import LedgerTradeCreate
from services.portfolio_ledger import append_events, summarize_ledger


PZU_SPLIT_DATE = datetime(2015, 11, 3)
PZU_SPLIT_RATIO = Decimal("10")
PZU_SPLIT_MARKER = "split_adjustment=PZU_1_to_10_2015-11-03"
PZU_TRANSFER_DATE_ESTIMATE = datetime(2026, 10, 2)
PZU_TRANSFER_FEE = Decimal("50")
PZU_SOURCE_PREFIX = "pzu_reconciliation source_id="
PRE_SPLIT_SOURCE_EVENT_COUNT = 11
PRE_SPLIT_RETAINED_QUANTITY = Decimal("12")
TRANSFER_QUANTITY = Decimal("136")
TRANSFER_SOURCE_IDS = {
    "pzu-transfer-out-mbank-2026-10-02",
    "pzu-transfer-in-bossa-2026-10-02",
    "pzu-hispw-buy-2026-10-02",
}


def _source_id(notes: str | None) -> str | None:
    if not notes or not notes.startswith(PZU_SOURCE_PREFIX):
        return None
    return notes[len(PZU_SOURCE_PREFIX):].split(";", 1)[0]


def _trade(
    event_type: str,
    *,
    broker: str,
    quantity: Decimal,
    unit_price: Decimal,
    commission: Decimal,
    occurred_at: datetime,
    source_id: str,
    notes: str,
) -> LedgerTradeCreate:
    return LedgerTradeCreate(
        event_type=event_type,
        symbol="PZU",
        broker=broker,
        account_type="STANDARD",
        quantity=quantity,
        unit_price=unit_price,
        currency="PLN",
        commission_amount=commission,
        commission_currency="PLN",
        commission_fx_rate_to_base=Decimal("1"),
        fx_rate_to_base=Decimal("1"),
        occurred_at=occurred_at,
        notes=f"{PZU_SOURCE_PREFIX}{source_id}; {notes}",
    )


def reconcile_pzu(db: Session, *, commit: bool) -> dict:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(728413902)"))

    try:
        events = list(db.scalars(select(PortfolioLedgerEvent)))
        mbank_pzu = [
            event for event in events
            if event.symbol == "PZU"
            and event.broker == "MBANK"
            and event.account_type == "STANDARD"
        ]
        pre_split = [
            event for event in mbank_pzu
            if event.occurred_at < PZU_SPLIT_DATE
            and event.notes
            and event.notes.startswith("eMakler source_id=")
        ]
        adjusted_rows = sum(PZU_SPLIT_MARKER in (event.notes or "") for event in pre_split)
        if adjusted_rows not in {0, len(pre_split)}:
            raise ValueError("PZU split adjustment is partially applied; refusing to continue")
        if not pre_split:
            raise ValueError("No imported pre-split PZU history found for MBANK")
        if len(pre_split) != PRE_SPLIT_SOURCE_EVENT_COUNT:
            raise ValueError(
                f"Expected {PRE_SPLIT_SOURCE_EVENT_COUNT} pre-split PZU events, "
                f"found {len(pre_split)}"
            )

        if adjusted_rows == 0:
            original_quantity = sum(
                Decimal(event.quantity or 0)
                * (1 if event.event_type == "BUY" else -1)
                for event in pre_split
            )
            if original_quantity != PRE_SPLIT_RETAINED_QUANTITY:
                raise ValueError(
                    f"Expected {PRE_SPLIT_RETAINED_QUANTITY} retained PZU shares before split, "
                    f"found {original_quantity}"
                )
            for event in pre_split:
                event.quantity = Decimal(event.quantity) * PZU_SPLIT_RATIO
                event.unit_price = (
                    Decimal(event.unit_price) / PZU_SPLIT_RATIO
                ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                event.notes = f"{event.notes}; {PZU_SPLIT_MARKER}"
            db.flush()

        found_source_ids = {
            source_id for event in events
            if (source_id := _source_id(event.notes)) is not None
        }
        existing_transfer_ids = found_source_ids & TRANSFER_SOURCE_IDS
        other_bossa_pzu = [
            event for event in events
            if event.symbol == "PZU" and event.broker == "BOSSA"
            and _source_id(event.notes) not in TRANSFER_SOURCE_IDS
        ]
        if other_bossa_pzu and not existing_transfer_ids:
            raise ValueError("BOSSA already has PZU ledger events without reconciliation markers")
        if existing_transfer_ids and existing_transfer_ids != TRANSFER_SOURCE_IDS:
            raise ValueError("PZU transfer events are partially present; refusing to continue")

        new_events = []
        if not existing_transfer_ids:
            summary = summarize_ledger(db.scalars(select(PortfolioLedgerEvent)))
            positions = {
                (position.broker, position.symbol, position.account_type): position
                for position in summary.positions
            }
            mbank_position = positions.get(("MBANK", "PZU", "STANDARD"))
            if mbank_position is None or mbank_position.quantity != TRANSFER_QUANTITY:
                found = str(mbank_position.quantity) if mbank_position else "none"
                raise ValueError(
                    f"Expected {TRANSFER_QUANTITY} split-adjusted PZU shares at MBANK, "
                    f"found {found}"
                )
            transfer_price = (
                mbank_position.cost_basis_base / TRANSFER_QUANTITY
            ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            new_events = [
                _trade(
                    "SELL", broker="MBANK", quantity=TRANSFER_QUANTITY,
                    unit_price=transfer_price, commission=PZU_TRANSFER_FEE,
                    occurred_at=PZU_TRANSFER_DATE_ESTIMATE,
                    source_id="pzu-transfer-out-mbank-2026-10-02",
                    notes=(
                        "estimated transfer date 2026-10-02; exact date absent from exports; "
                        "FIFO cost-matched; user-reported transfer fee 50 PLN"
                    ),
                ),
                _trade(
                    "BUY", broker="BOSSA", quantity=TRANSFER_QUANTITY,
                    unit_price=transfer_price, commission=Decimal("0"),
                    occurred_at=PZU_TRANSFER_DATE_ESTIMATE,
                    source_id="pzu-transfer-in-bossa-2026-10-02",
                    notes="estimated transfer date 2026-10-02; paired with mBank transfer-out",
                ),
                _trade(
                    "BUY", broker="BOSSA", quantity=Decimal("8"),
                    unit_price=Decimal("69.78"), commission=Decimal("5"),
                    occurred_at=datetime(2026, 10, 2, 7, 30, 32),
                    source_id="pzu-hispw-buy-2026-10-02",
                    notes="hisPW.csv line 2; 8 shares at 69.78 PLN, commission 5 PLN",
                ),
            ]
            append_events(db, new_events)
        else:
            transfer_price = next(
                Decimal(event.unit_price)
                for event in events
                if _source_id(event.notes) == "pzu-transfer-out-mbank-2026-10-02"
            )

        final_summary = summarize_ledger(db.scalars(select(PortfolioLedgerEvent)))
        final_positions = {
            (position.broker, position.symbol, position.account_type): position
            for position in final_summary.positions
        }
        mbank_final = final_positions.get(("MBANK", "PZU", "STANDARD"))
        bossa_final = final_positions.get(("BOSSA", "PZU", "STANDARD"))
        if mbank_final is None or mbank_final.quantity != 0:
            raise ValueError("Expected the MBANK PZU position to be fully transferred")
        if bossa_final is None or bossa_final.quantity != Decimal("144"):
            raise ValueError("Expected the BOSSA PZU position to contain 144 shares")

        result = {
            "pre_split_events_adjusted": len(pre_split) if adjusted_rows == 0 else 0,
            "new_transfer_events": len(new_events),
            "already_reconciled": bool(existing_transfer_ids),
            "transfer_date_estimate": PZU_TRANSFER_DATE_ESTIMATE.date().isoformat(),
            "transfer_fee_pln": PZU_TRANSFER_FEE,
            "transfer_price_per_share": transfer_price,
            "mbank_pzu_quantity": mbank_final.quantity,
            "bossa_pzu_quantity": bossa_final.quantity,
            "bossa_pzu_cost_basis_pln": bossa_final.cost_basis_base,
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
    parser.add_argument("--commit", action="store_true", help="Persist the PZU reconciliation")
    args = parser.parse_args(argv)
    try:
        with SessionLocal() as db:
            result = reconcile_pzu(db, commit=args.commit)
    except (ValueError, SQLAlchemyError) as exc:
        print(f"PZU reconciliation failed: {exc}", file=sys.stderr)
        return 1
    print("Committed" if args.commit else "Preview only; no database changes persisted.")
    for key, value in result.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())