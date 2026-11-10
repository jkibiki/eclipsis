"""Parse mBank eMakler transaction exports and print a privacy-safe preview."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import PortfolioLedgerEvent, SessionLocal
from schemas import LedgerTradeCreate
from services.portfolio_ledger import append_events


EXPECTED_HEADER = (
    "Czas transakcji", "Papier", "Giełda", "K/S", "Liczba", "Kurs",
    "Waluta", "Prowizja", "Waluta", "Wartość", "Waluta",
)
WARSAW = ZoneInfo("Europe/Warsaw")
ZERO = Decimal("0")
BROKER = "MBANK"
ACCOUNT_TYPE = "STANDARD"
IMPORT_NOTE_PREFIX = "eMakler source_id="
PAPER_SYMBOLS = {
    "AGROTON": "AGT",
    "ALIOR1": "ALIOR",
    "BLOOBER": "BLO",
    "ENERGA4": "ENERGA",
    "ERSTEPL": "EBP",
    "IDEABANK PDA": "IDA",
    "JUJUBEE-PDA": "JUJUBEE",
    "MAGELLAN": "MAG",
    "MERCATOR-PDA": "MERCATOR",
    "NEWAG1": "NEWAG",
    "PKPCARGOIPO": "PKPCARGO",
    "SOFTBANK GRP": "SFT0.F",
    "SYNTHOS": "SNS",
    "WIRTUALNA-PD": "WP",
}
ETFW20L_LIQUIDATION_DATE = datetime(2021, 5, 5)
ETFW20L_LIQUIDATION_QUANTITY = Decimal("20")
ETFW20L_FINAL_NAV_EUR = Decimal("55.10")
ETFW20L_NBP_EUR_PLN = Decimal("4.5752")
ETFW20L_LIQUIDATION_SOURCE_ID = "etfw20l-liquidation-estimate-2021-05-05"


@dataclass(frozen=True)
class EmaklerTransaction:
    occurred_at: datetime
    paper: str
    exchange: str
    event_type: str
    quantity: Decimal
    unit_price: Decimal
    currency: str
    commission_amount: Decimal
    commission_currency: str
    settlement_amount: Decimal
    settlement_currency: str
    source_id: str

    @property
    def fx_rate_to_base(self) -> Decimal | None:
        if self.currency == "PLN":
            return Decimal("1")
        if self.settlement_currency == "PLN":
            notional = self.quantity * self.unit_price
            if notional > ZERO:
                return self.settlement_amount / notional
        return None


def _decimal(value: str, *, field: str, line: int) -> Decimal:
    normalized = value.strip().replace("\u00a0", "").replace(" ", "")
    if "," in normalized:
        normalized = normalized.replace(".", "").replace(",", ".")
    try:
        result = Decimal(normalized)
    except InvalidOperation:
        raise ValueError(f"CSV line {line}: invalid {field}") from None
    if not result.is_finite():
        raise ValueError(f"CSV line {line}: invalid {field}")
    return result


def _parse_file(path: Path) -> list[tuple[int, list[str]]]:
    for encoding in ("utf-8-sig", "cp1250"):
        try:
            with path.open(encoding=encoding, newline="") as stream:
                reader = csv.reader(stream, delimiter=";")
                for row in reader:
                    if tuple(cell.strip() for cell in row) == EXPECTED_HEADER:
                        records = []
                        for values in reader:
                            if not values or not any(cell.strip() for cell in values):
                                continue
                            if len(values) != len(EXPECTED_HEADER):
                                raise ValueError(
                                    f"CSV line {reader.line_num}: expected "
                                    f"{len(EXPECTED_HEADER)} columns, got {len(values)}"
                                )
                            records.append((reader.line_num, values))
                        return records
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path.name}: transaction table header not found")


def read_transactions(paths: list[Path]) -> list[EmaklerTransaction]:
    occurrences: dict[str, int] = {}
    transactions = []
    for path in sorted(paths, key=lambda item: item.name.casefold()):
        for line, row in _parse_file(path):
            try:
                local_time = datetime.strptime(row[0].strip(), "%d.%m.%Y %H:%M:%S")
            except ValueError:
                raise ValueError(f"CSV line {line}: invalid transaction time") from None
            occurred_at = local_time.replace(tzinfo=WARSAW).astimezone(timezone.utc)
            paper = row[1].strip().upper()
            exchange = row[2].strip().upper()
            side = row[3].strip().upper()
            if not paper or side not in {"K", "S"}:
                raise ValueError(f"CSV line {line}: invalid paper or side")
            quantity = _decimal(row[4], field="quantity", line=line)
            unit_price = _decimal(row[5], field="unit price", line=line)
            currency = row[6].strip().upper()
            commission_amount = _decimal(row[7], field="commission", line=line)
            commission_currency = row[8].strip().upper()
            settlement_amount = _decimal(row[9], field="settlement value", line=line)
            settlement_currency = row[10].strip().upper()
            currencies = (currency, commission_currency, settlement_currency)
            if any(not re.fullmatch(r"[A-Z]{3}", code) for code in currencies):
                raise ValueError(f"CSV line {line}: invalid currency")
            if quantity <= ZERO or unit_price < ZERO or commission_amount < ZERO:
                raise ValueError(f"CSV line {line}: invalid transaction amount")
            fingerprint = hashlib.sha256(
                "\x1f".join(cell.strip() for cell in row).encode("utf-8")
            ).hexdigest()
            occurrence = occurrences.get(fingerprint, 0)
            occurrences[fingerprint] = occurrence + 1
            transactions.append(EmaklerTransaction(
                occurred_at=occurred_at.replace(tzinfo=None),
                paper=paper,
                exchange=exchange,
                event_type="BUY" if side == "K" else "SELL",
                quantity=quantity,
                unit_price=unit_price,
                currency=currency,
                commission_amount=commission_amount,
                commission_currency=commission_currency,
                settlement_amount=settlement_amount,
                settlement_currency=settlement_currency,
                source_id=f"{fingerprint}:{occurrence}",
            ))
    if not transactions:
        raise ValueError("No eMakler transactions found")
    return sorted(transactions, key=lambda item: item.occurred_at)


def preview(transactions: list[EmaklerTransaction]) -> dict:
    fees: dict[str, Decimal] = {}
    currencies: dict[str, int] = {}
    exchanges: dict[str, int] = {}
    events: dict[str, int] = {}
    papers = set()
    unresolved_fx = 0
    for item in transactions:
        fees[item.commission_currency] = (
            fees.get(item.commission_currency, ZERO) + item.commission_amount
        )
        currencies[item.currency] = currencies.get(item.currency, 0) + 1
        exchanges[item.exchange] = exchanges.get(item.exchange, 0) + 1
        events[item.event_type] = events.get(item.event_type, 0) + 1
        papers.add(item.paper)
        if item.fx_rate_to_base is None:
            unresolved_fx += 1
    return {
        "transactions": len(transactions),
        "distinct_papers": len(papers),
        "first_day": transactions[0].occurred_at.date().isoformat(),
        "last_day": transactions[-1].occurred_at.date().isoformat(),
        "events": events,
        "exchanges": exchanges,
        "trade_currencies": currencies,
        "commission_totals": fees,
        "unresolved_fx": unresolved_fx,
    }


def build_events(transactions: list[EmaklerTransaction]) -> list[LedgerTradeCreate]:
    events = []
    for item in transactions:
        rate = item.fx_rate_to_base
        if rate is not None:
            rate = rate.quantize(Decimal("0.000000000001"), rounding=ROUND_HALF_UP)
        events.append(LedgerTradeCreate(
            event_type=item.event_type,
            symbol=PAPER_SYMBOLS.get(item.paper, item.paper),
            broker=BROKER,
            account_type=ACCOUNT_TYPE,
            quantity=item.quantity,
            unit_price=item.unit_price,
            currency=item.currency,
            commission_amount=item.commission_amount,
            commission_currency=item.commission_currency,
            commission_fx_rate_to_base=(
                Decimal("1") if item.commission_currency == "PLN" else None
            ),
            fx_rate_to_base=rate,
            occurred_at=item.occurred_at,
            notes=(
                f"{IMPORT_NOTE_PREFIX}{item.source_id}; "
                f"source_paper={item.paper}; source_exchange={item.exchange}"
            ),
        ))

    events.append(LedgerTradeCreate(
        event_type="SELL",
        symbol="ETFW20L",
        broker=BROKER,
        account_type=ACCOUNT_TYPE,
        quantity=ETFW20L_LIQUIDATION_QUANTITY,
        unit_price=ETFW20L_FINAL_NAV_EUR,
        currency="EUR",
        commission_amount=ZERO,
        commission_currency="EUR",
        commission_fx_rate_to_base=ETFW20L_NBP_EUR_PLN,
        fx_rate_to_base=ETFW20L_NBP_EUR_PLN,
        occurred_at=ETFW20L_LIQUIDATION_DATE,
        notes=(
            f"{IMPORT_NOTE_PREFIX}{ETFW20L_LIQUIDATION_SOURCE_ID}; "
            "estimated liquidation: 55.10 EUR/unit final NAV, "
            "NBP EUR/PLN 4.5752, estimated gross 5041.87 PLN"
        ),
    ))
    return events


def _source_id(notes: str | None) -> str | None:
    if not notes or not notes.startswith(IMPORT_NOTE_PREFIX):
        return None
    return notes[len(IMPORT_NOTE_PREFIX):].split(";", 1)[0]


def load_events(
    db: Session, events: list[LedgerTradeCreate], *, commit: bool,
) -> tuple[int, int]:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(728413902)"))
    existing_notes = db.scalars(
        select(PortfolioLedgerEvent.notes).where(
            PortfolioLedgerEvent.broker == BROKER,
            PortfolioLedgerEvent.notes.like(f"{IMPORT_NOTE_PREFIX}%"),
        )
    )
    existing_ids = {source_id for note in existing_notes if (source_id := _source_id(note))}
    pending = [event for event in events if _source_id(event.notes) not in existing_ids]
    skipped = len(events) - len(pending)
    try:
        if pending:
            append_events(db, pending)
        if commit:
            db.commit()
        else:
            db.rollback()
        return len(pending), skipped
    except (ValueError, SQLAlchemyError):
        db.rollback()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files", nargs="*", type=Path,
        help="eMakler transaction CSVs (default: matching files under data/)",
    )
    parser.add_argument("--commit", action="store_true", help="Persist validated ledger events")
    args = parser.parse_args(argv)
    paths = args.files or sorted(Path("data").glob("eMAKLER_historia_transakcji*.Csv"))
    try:
        transactions = read_transactions(paths)
        result = preview(transactions)
        events = build_events(transactions)
        with SessionLocal() as db:
            imported, skipped = load_events(db, events, commit=args.commit)
    except (OSError, ValueError, SQLAlchemyError) as exc:
        print(f"Preview failed: {exc}", file=sys.stderr)
        return 1
    print("Committed" if args.commit else "Validated preview only; no database writes persisted.")
    for key, value in result.items():
        print(f"{key}: {value}")
    print(f"ledger_events: {len(events)}")
    print(f"new_events: {imported}")
    print(f"already_imported: {skipped}")
    print("estimated_ETFW20L_liquidation_gross_PLN: 5041.87")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())