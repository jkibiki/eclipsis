"""Initial CSV load into the parallel ledger. Dry-run unless --commit is supplied."""

import argparse
import csv
import sys
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import SessionLocal
from schemas import LedgerDividendCreate, LedgerEventCreate, LedgerTradeCreate, ledger_event_adapter
from services.portfolio_ledger import append_events


def read_events(path: Path) -> list[LedgerEventCreate]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames
        allowed = set(LedgerTradeCreate.model_fields) | set(LedgerDividendCreate.model_fields)
        if not fields or len(fields) != len(set(fields)) or not set(fields) <= allowed:
            raise ValueError("CSV contains missing, duplicate or unsupported column headers")
        events = []
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"CSV line {reader.line_num}: incorrect number of columns")
            try:
                events.append(ledger_event_adapter.validate_python({
                    key: value.strip() for key, value in row.items() if value.strip()
                }))
            except ValidationError as exc:
                raise ValueError(f"CSV line {reader.line_num}: {exc}") from exc
    if not events:
        raise ValueError("CSV contains no events")
    # Python's stable sort preserves CSV order for trades with identical timestamps.
    return sorted(events, key=lambda event: event.occurred_at)


def load_initial(db: Session, events: list[LedgerEventCreate], *, commit: bool) -> int:
    try:
        imported = append_events(db, events, require_empty=True)
        count = len(imported)
        if commit:
            db.commit()
        else:
            db.rollback()
        return count
    except (ValueError, SQLAlchemyError):
        db.rollback()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--commit", action="store_true", help="Persist the entire initial load")
    args = parser.parse_args(argv)
    try:
        events = read_events(args.csv_file)
        with SessionLocal() as db:
            count = load_initial(db, events, commit=args.commit)
    except (ValueError, OSError, SQLAlchemyError) as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1
    print(f"{'Imported' if args.commit else 'Validated (no writes persisted)'}: {count} events")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
