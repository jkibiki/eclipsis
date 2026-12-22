"""Parse XTB account workbooks and append their supported ledger events."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
from io import BytesIO
import re
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import PortfolioLedgerEvent
from schemas import LedgerDividendCreate, LedgerEventCreate, LedgerTradeCreate
from services.portfolio_ledger import append_events

BASE_CURRENCY = "PLN"
FX_MARKUP = Decimal("0.005")
CENT = Decimal("0.01")
EIGHT_PLACES = Decimal("0.00000001")
TWELVE_PLACES = Decimal("0.000000000001")
SOURCE_PREFIX = "XTB source_id="

TRADE_COMMENT = re.compile(
    r"^(?:OPEN|CLOSE)\s+(?:BUY|SELL)\s+"
    r"(?:(?P<comment_symbol>[A-Z0-9][A-Z0-9.-]*)\s+)?"
    r"(?P<quantity>\d+(?:\.\d+)?)(?:/\d+(?:\.\d+)?)?"
    r"\s*@\s*(?P<price>\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)
SOURCE_IDS = re.compile(r"(?:source_id|fee_source_id|withholding_source_id)=([^;,\s]+)")
LEGACY_XTB_SOURCE = re.compile(r"^XTB cash operation ([^;\s]+)")

CURRENCY_BY_SUFFIX = {
    "AT": "EUR",
    "BE": "EUR",
    "CH": "CHF",
    "CZ": "CZK",
    "DE": "EUR",
    "DK": "DKK",
    "ES": "EUR",
    "FR": "EUR",
    "HU": "HUF",
    "IT": "EUR",
    "NL": "EUR",
    "NO": "NOK",
    "PL": "PLN",
    "PT": "EUR",
    "SE": "SEK",
    "UK": "GBP",
    "US": "USD",
}


@dataclass(frozen=True)
class XtbImportBatch:
    account_type: str
    events: list[LedgerEventCreate]
    ignored_operations: int


@dataclass(frozen=True)
class XtbImportResult:
    new_events: int
    already_imported: int
    matched_manual: int
    committed: bool


@dataclass(frozen=True)
class _CashOperation:
    operation_type: str
    symbol: str
    occurred_at: datetime
    amount: Decimal
    source_id: str
    comment: str
    position_id: str | None


@dataclass
class _Trade:
    event: LedgerTradeCreate
    source_id: str
    position_id: str | None
    amount: Decimal


def _decimal(value: object, field: str) -> Decimal:
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"Nieprawidłowa wartość w polu {field}.") from None
    if not result.is_finite():
        raise ValueError(f"Nieprawidłowa wartość w polu {field}.")
    return result


def _source_id(value: object) -> str | None:
    if value is None or not str(value).strip():
        return None
    identifier = str(value).strip()
    try:
        number = Decimal(identifier)
    except InvalidOperation:
        return identifier
    if number.is_finite() and number == number.to_integral_value():
        return str(int(number))
    return str(number.normalize())


def _event_currency(symbol: str) -> str:
    suffix = symbol.rsplit(".", 1)[-1] if "." in symbol else ""
    currency = CURRENCY_BY_SUFFIX.get(suffix.upper())
    if currency is None:
        raise ValueError(
            f"Nie można ustalić waluty instrumentu {symbol}; import przerwany."
        )
    return currency


def _utc_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time.min)
    elif isinstance(value, (int, float, Decimal)):
        try:
            parsed = from_excel(value)
        except (OverflowError, TypeError, ValueError):
            raise ValueError("Nieprawidłowy czas operacji w eksporcie XTB.") from None
        if isinstance(parsed, date) and not isinstance(parsed, datetime):
            parsed = datetime.combine(parsed, time.min)
    else:
        raise ValueError("Nieprawidłowy czas operacji w eksporcie XTB.")
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _round(value: Decimal, quantum: Decimal) -> Decimal:
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def _parse_workbook_rows(content: bytes) -> tuple[str, list[_CashOperation], int]:
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError):
        raise ValueError("Nie można odczytać pliku XLSX z XTB.") from None
    try:
        if "Cash Operations" not in workbook.sheetnames:
            raise ValueError("W pliku XTB nie znaleziono arkusza Cash Operations.")
        sheet = workbook["Cash Operations"]
        sheet.reset_dimensions()
        required = {
            "Type", "Ticker", "Time", "Amount", "ID", "Comment", "Position ID",
        }
        header_row = None
        columns: dict[str, int] = {}
        for row_number, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            normalized = {
                str(value).strip(): index
                for index, value in enumerate(row)
                if value is not None and str(value).strip()
            }
            if required <= normalized.keys():
                header_row, columns = row_number, normalized
                break
        if header_row is None:
            raise ValueError("Nie rozpoznano tabeli Cash Operations w pliku XTB.")

        operations: list[_CashOperation] = []
        ignored = 0
        recognized = {
            "Stock purchase", "Stock sell", "Dividend", "Withholding tax", "SEC fee",
        }
        for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
            operation_type = row[columns["Type"]] if columns["Type"] < len(row) else None
            if operation_type is None or not str(operation_type).strip():
                continue
            operation_type = str(operation_type).strip()
            if operation_type not in recognized:
                ignored += 1
                continue
            get = lambda name: row[columns[name]] if columns[name] < len(row) else None
            symbol = str(get("Ticker") or "").strip().upper()
            if not symbol and operation_type in {"Stock purchase", "Stock sell", "Dividend"}:
                raise ValueError("Operacja XTB nie ma tickera; import przerwany.")
            occurred_at = _utc_datetime(get("Time"))
            amount = _decimal(get("Amount"), "Amount")
            position_id = _source_id(get("Position ID"))
            source_id = _source_id(get("ID"))
            if source_id is None:
                fingerprint = "\x1f".join((
                    operation_type, symbol, occurred_at.isoformat(), str(amount),
                    str(get("Comment") or "").strip(), position_id or "",
                ))
                source_id = "derived-" + hashlib.sha256(
                    fingerprint.encode("utf-8")
                ).hexdigest()
            operations.append(_CashOperation(
                operation_type=operation_type,
                symbol=symbol,
                occurred_at=occurred_at,
                amount=amount,
                source_id=source_id,
                comment=str(get("Comment") or "").strip(),
                position_id=position_id,
            ))
        return header_row, operations, ignored
    finally:
        workbook.close()


def parse_xtb_workbook(file_name: str, content: bytes) -> XtbImportBatch:
    """Parse an XTB IKE_/PLN_ workbook without reading open-position snapshots."""
    filename = file_name.strip()
    if not re.fullmatch(r"(?:IKE|PLN)_[A-Za-z0-9._-]+\.xlsx", filename, re.IGNORECASE):
        raise ValueError("Wyślij plik XLSX XTB o nazwie zaczynającej się od IKE_ lub PLN_.")
    account_type = "IKE" if filename[:4].upper() == "IKE_" else "STANDARD"
    _, operations, ignored = _parse_workbook_rows(content)

    trades: list[_Trade] = []
    dividends: list[_CashOperation] = []
    withholding: list[_CashOperation] = []
    fees: list[_CashOperation] = []
    seen_sources: set[str] = set()

    for operation in operations:
        if operation.operation_type == "Stock purchase":
            event_type = "BUY"
        elif operation.operation_type == "Stock sell":
            event_type = "SELL"
        else:
            if operation.operation_type == "Dividend":
                dividends.append(operation)
            elif operation.operation_type == "Withholding tax":
                withholding.append(operation)
            elif operation.operation_type == "SEC fee":
                fees.append(operation)
            continue

        if operation.source_id in seen_sources:
            continue
        seen_sources.add(operation.source_id)
        match = TRADE_COMMENT.fullmatch(operation.comment)
        if match is None:
            raise ValueError("Nie rozpoznano opisu transakcji XTB; import przerwany.")
        comment_symbol = match.group("comment_symbol")
        if comment_symbol and comment_symbol.upper() != operation.symbol:
            raise ValueError("Ticker w opisie transakcji nie zgadza się z tabelą XTB.")
        quantity = _decimal(match.group("quantity"), "quantity")
        unit_price = _decimal(match.group("price"), "unit price")
        currency = _event_currency(operation.symbol)
        notional = quantity * unit_price
        cash_amount = abs(operation.amount)
        if quantity <= 0 or unit_price < 0 or notional <= 0 or cash_amount <= 0:
            raise ValueError("Transakcja XTB ma nieprawidłową ilość lub kwotę.")

        commission = Decimal("0")
        commission_currency = "PLN"
        commission_rate = Decimal("1")
        fx_fee = Decimal("0")
        fx_fee_currency = None
        fx_fee_rate = None
        if currency == BASE_CURRENCY:
            difference = (
                cash_amount - notional if event_type == "BUY"
                else notional - cash_amount
            )
            if difference < Decimal("-0.02"):
                raise ValueError("Kwota rozliczenia nie zgadza się z transakcją XTB.")
            commission = max(Decimal("0"), difference)
        else:
            direction = Decimal("1") + FX_MARKUP if event_type == "BUY" else Decimal("1") - FX_MARKUP
            fx_rate = cash_amount / (notional * direction)
            if not fx_rate.is_finite() or fx_rate <= 0:
                raise ValueError("Nie można wyliczyć kursu FX dla transakcji XTB.")
            fx_fee = _round(notional * fx_rate * FX_MARKUP, EIGHT_PLACES)
            fx_fee_currency = BASE_CURRENCY
            fx_fee_rate = Decimal("1")

        notes = f"{SOURCE_PREFIX}{operation.source_id}; XTB cash operation"
        trades.append(_Trade(
            event=LedgerTradeCreate(
                event_type=event_type,
                symbol=operation.symbol,
                broker="XTB",
                account_type=account_type,
                quantity=quantity,
                unit_price=unit_price,
                currency=currency,
                fx_rate_to_base=(
                    Decimal("1") if currency == BASE_CURRENCY
                    else _round(fx_rate, TWELVE_PLACES)
                ),
                commission_amount=_round(commission, EIGHT_PLACES),
                commission_currency=commission_currency,
                commission_fx_rate_to_base=commission_rate,
                fx_fee_amount=fx_fee,
                fx_fee_currency=fx_fee_currency,
                fx_fee_rate_to_base=fx_fee_rate,
                occurred_at=operation.occurred_at,
                notes=notes,
            ),
            source_id=operation.source_id,
            position_id=operation.position_id,
            amount=cash_amount,
        ))

    for fee in fees:
        if fee.source_id in seen_sources:
            continue
        candidates = [
            trade for trade in trades
            if fee.position_id and trade.position_id == fee.position_id
            and trade.event.occurred_at.date() == fee.occurred_at.date()
        ]
        if not candidates:
            candidates = [
                trade for trade in trades
                if trade.event.symbol == fee.symbol
                and abs((trade.event.occurred_at.date() - fee.occurred_at.date()).days) <= 1
            ]
        if not candidates:
            ignored += 1
            continue
        selected = min(
            candidates,
            key=lambda trade: abs((trade.event.occurred_at - fee.occurred_at).total_seconds()),
        )
        current = selected.event
        selected.event = current.model_copy(update={
            "commission_amount": current.commission_amount + abs(fee.amount),
            "commission_currency": BASE_CURRENCY,
            "commission_fx_rate_to_base": Decimal("1"),
            "notes": f"{current.notes}; fee_source_id={fee.source_id}",
        })
        seen_sources.add(fee.source_id)

    tax_by_dividend: dict[str, list[_CashOperation]] = defaultdict(list)
    unmatched_tax: list[_CashOperation] = []
    for tax in withholding:
        candidates = [
            dividend for dividend in dividends
            if dividend.symbol == tax.symbol
            and abs((dividend.occurred_at.date() - tax.occurred_at.date()).days) <= 1
        ]
        if not candidates:
            unmatched_tax.append(tax)
            continue
        selected = min(
            candidates,
            key=lambda dividend: abs((dividend.occurred_at - tax.occurred_at).total_seconds()),
        )
        tax_by_dividend[selected.source_id].append(tax)
    if unmatched_tax:
        raise ValueError("Nie można przypisać potrącenia podatku do dywidendy XTB.")

    events: list[LedgerEventCreate] = [trade.event for trade in trades]
    for dividend in dividends:
        tax_rows = tax_by_dividend.get(dividend.source_id, [])
        tax_ids = [row.source_id for row in tax_rows]
        duplicate_ids = [dividend.source_id, *tax_ids]
        if any(source_id in seen_sources for source_id in duplicate_ids):
            continue
        seen_sources.update(duplicate_ids)
        notes = f"{SOURCE_PREFIX}{dividend.source_id}; XTB cash dividend"
        for tax_id in tax_ids:
            notes += f"; withholding_source_id={tax_id}"
        events.append(LedgerDividendCreate(
            event_type="DIVIDEND",
            symbol=dividend.symbol,
            broker="XTB",
            account_type=account_type,
            gross_amount=abs(dividend.amount) + sum(
                (abs(row.amount) for row in tax_rows), Decimal("0")
            ),
            tax_amount=sum((abs(row.amount) for row in tax_rows), Decimal("0")),
            currency=BASE_CURRENCY,
            fx_rate_to_base=Decimal("1"),
            commission_amount=Decimal("0"),
            commission_currency=BASE_CURRENCY,
            commission_fx_rate_to_base=Decimal("1"),
            occurred_at=dividend.occurred_at,
            notes=notes,
        ))
    events.sort(key=lambda event: event.occurred_at)
    return XtbImportBatch(account_type, events, ignored)


def _source_ids(notes: str | None) -> set[str]:
    if not notes:
        return set()
    identifiers = set(SOURCE_IDS.findall(notes))
    if legacy := LEGACY_XTB_SOURCE.match(notes):
        identifiers.add(legacy.group(1))
    return identifiers


def _duplicate_key(event: LedgerEventCreate) -> tuple[object, ...]:
    common = (
        event.event_type, event.symbol, event.broker, event.account_type,
        event.occurred_at.date(),
    )
    if event.event_type in {"BUY", "SELL"}:
        return (*common, event.quantity, event.unit_price)
    fx_rate = Decimal(event.fx_rate_to_base or 1)
    return (
        *common,
        _round(Decimal(event.gross_amount) * fx_rate, CENT),
        _round(Decimal(event.tax_amount or Decimal("0")) * fx_rate, CENT),
    )


def load_xtb_events(
    db: Session,
    events: list[LedgerEventCreate],
    *,
    commit: bool,
) -> XtbImportResult:
    """Validate and optionally commit a whole XTB batch with safe duplicate checks."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(728413902)"))
    try:
        existing_events = list(db.scalars(select(PortfolioLedgerEvent)))
        existing_source_ids = set()
        duplicate_counts: Counter[tuple[object, ...]] = Counter()
        manual_counts: Counter[tuple[object, ...]] = Counter()
        for existing in existing_events:
            identifiers = _source_ids(existing.notes)
            if identifiers:
                existing_source_ids.update(identifiers)
            if (
                existing.broker == "XTB"
                and existing.notes
                and (
                    existing.notes.startswith("Manual Telegram trade")
                    or existing.notes.startswith("XTB cash operation")
                    or existing.notes.startswith(SOURCE_PREFIX)
                )
            ):
                key = _duplicate_key(existing)
                duplicate_counts[key] += 1
                if existing.notes.startswith("Manual Telegram trade"):
                    manual_counts[key] += 1

        pending: list[LedgerEventCreate] = []
        seen_candidate_sources: set[str] = set()
        skipped = matched_manual = 0
        for event in events:
            identifiers = _source_ids(event.notes)
            if identifiers & (existing_source_ids | seen_candidate_sources):
                skipped += 1
                continue
            key = _duplicate_key(event)
            if duplicate_counts[key]:
                duplicate_counts[key] -= 1
                skipped += 1
                if manual_counts[key]:
                    manual_counts[key] -= 1
                    matched_manual += 1
                continue
            pending.append(event)
            seen_candidate_sources.update(identifiers)

        if pending:
            append_events(db, pending)
        if commit:
            db.commit()
        else:
            db.rollback()
        return XtbImportResult(
            new_events=len(pending),
            already_imported=skipped,
            matched_manual=matched_manual,
            committed=commit and bool(pending),
        )
    except (ValueError, SQLAlchemyError):
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
