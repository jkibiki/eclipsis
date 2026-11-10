"""Backfill daily Yahoo closes for instruments found in eMakler exports.

Dry-run by default; pass ``--commit`` to persist available history.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sys

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import Instrument, PriceHistory, SessionLocal
from prices.providers import ISO_CURRENCIES, YFinanceProvider
from services.time_display import warsaw_today

if __package__:
    from scripts.import_emakler_transactions import PAPER_SYMBOLS, read_transactions
else:
    from import_emakler_transactions import PAPER_SYMBOLS, read_transactions


YAHOO_TICKERS = {
    "11BIT": "11B.WA",
    "ALIOR": "ALR.WA",
    "ALLEGRO": "ALE.WA",
    "ASSECOPOL": "ACP.WA",
    "BENEFIT": "BFT.WA",
    "BLO": "BLO.WA",
    "CDPROJEKT": "CDR.WA",
    "CIGAMES": "CIG.WA",
    "ENERGA": "ENG.WA",
    "EUROCASH": "EUR.WA",
    "GRUPAAZOTY": "ATT.WA",
    "JUJUBEE": "JJB.WA",
    "KGHM": "KGH.WA",
    "KRUK": "KRU.WA",
    "MAG": "MAG.WA",
    "MERCATOR": "MRC.WA",
    "MODIVO": "MDV.WA",
    "NEWAG": "NWG.WA",
    "ORANGEPL": "OPL.WA",
    "PEKAO": "PEO.WA",
    "PKNORLEN": "PKN.WA",
    "PKOBP": "PKO.WA",
    "PKPCARGO": "PKP.WA",
    "SFT0.F": "SFT0.F",
    "SOFTBANK GRP": "SFT0.F",
    "SYNTHOS": "SNS.WA",
    "TVN": "TVN.WA",
    "VIVID": "VVD.WA",
    "WAWEL": "WWL.WA",
    "WP": "WPL.WA",
}
YAHOO_CURRENCY_CODES = {
    "GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS",
}


def yahoo_ticker(symbol: str) -> str:
    return YAHOO_TICKERS.get(symbol, f"{symbol}.PL")


def history_rows(
    symbol: str,
    history,
    currency: str,
    instrument_id: int | None = None,
) -> list[PriceHistory]:
    rows = []
    for index, row in history.iterrows():
        try:
            day = index.date()
            price = Decimal(str(row["Close"]))
        except (AttributeError, KeyError, InvalidOperation, TypeError, ValueError):
            continue
        if not price.is_finite() or price <= 0:
            continue
        rows.append(PriceHistory(
            symbol=symbol,
            price=price,
            currency=currency,
            timestamp=datetime.combine(day, time.min),
            trading_date=day,
            source="yfinance",
            instrument_id=instrument_id,
            adjusted=False,
        ))
    return rows


def _currency(metadata: object, fallback: str) -> str:
    raw_currency = metadata.get("currency") if isinstance(metadata, dict) else None
    if isinstance(raw_currency, str):
        value = YAHOO_CURRENCY_CODES.get(raw_currency, raw_currency)
        if value in ISO_CURRENCIES:
            return value
    if fallback not in ISO_CURRENCIES:
        raise ValueError("No valid currency metadata or transaction currency")
    return fallback


def fetch_history(
    provider: YFinanceProvider,
    symbol: str,
    start: date,
    end: date,
    fallback_currency: str,
    instrument_id: int | None,
) -> list[PriceHistory]:
    provider._limiter.wait()
    ticker = provider._ticker(yahoo_ticker(symbol))
    history = ticker.history(
        start=start.isoformat(),
        end=(end + timedelta(days=1)).isoformat(),
        interval="1d",
        auto_adjust=False,
        actions=False,
        timeout=10,
        raise_errors=True,
    )
    if history.empty:
        return []
    metadata = getattr(getattr(ticker, "_price_history", None), "_history_metadata", None)
    currency = _currency(metadata, fallback_currency)
    return history_rows(symbol, history, currency, instrument_id)


def instrument_ranges(transactions) -> dict[str, tuple[date, str]]:
    result: dict[str, tuple[date, str]] = {}
    for item in transactions:
        symbol = PAPER_SYMBOLS.get(item.paper, item.paper)
        existing = result.get(symbol)
        if existing is None:
            result[symbol] = item.occurred_at.date(), item.currency
        elif item.occurred_at.date() < existing[0]:
            result[symbol] = item.occurred_at.date(), existing[1]
    return result


def filter_transactions(transactions, symbols: list[str]):
    if not symbols:
        return transactions
    requested = {
        "MODIVO" if symbol.strip().upper() == "CCC" else symbol.strip().upper()
        for symbol in symbols
    }
    selected = [
        item for item in transactions
        if item.paper in requested
        or PAPER_SYMBOLS.get(item.paper, item.paper) in requested
    ]
    if not selected:
        raise ValueError("No transactions match the requested symbols")
    return selected


def backfill(
    db: Session,
    transactions,
    *,
    end: date,
    commit: bool,
) -> tuple[int, int, dict[str, str]]:
    ranges = instrument_ranges(transactions)
    instruments = {
        item.symbol: item
        for item in db.scalars(select(Instrument).where(Instrument.symbol.in_(ranges)))
    }
    provider = YFinanceProvider(requests_per_minute=30)
    downloaded: list[PriceHistory] = []
    failures: dict[str, str] = {}
    try:
        for symbol, (start, currency) in ranges.items():
            try:
                downloaded.extend(fetch_history(
                    provider, symbol, start, end, currency,
                    instruments[symbol].id if symbol in instruments else None,
                ))
            except Exception as exc:
                failures[symbol] = type(exc).__name__
    finally:
        provider.close()

    if not downloaded:
        if commit:
            db.commit()
        else:
            db.rollback()
        return 0, 0, failures

    symbols = {row.symbol for row in downloaded}
    existing = {
        (row.symbol, row.trading_date or row.timestamp.date())
        for row in db.scalars(
            select(PriceHistory).where(
                PriceHistory.symbol.in_(symbols),
                PriceHistory.source == "yfinance",
                PriceHistory.timestamp >= datetime.combine(min(r[0] for r in ranges.values()), time.min),
                PriceHistory.timestamp < datetime.combine(end + timedelta(days=1), time.min),
            )
        )
    }
    pending = [
        row for row in downloaded
        if (row.symbol, row.trading_date or row.timestamp.date()) not in existing
    ]
    try:
        if pending:
            db.add_all(pending)
            db.flush()
        if commit:
            db.commit()
        else:
            db.rollback()
        return len(pending), len(downloaded) - len(pending), failures
    except SQLAlchemyError:
        db.rollback()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument(
        "--symbol", action="append", default=[],
        help="Limit the backfill to one or more source/canonical symbols",
    )
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--commit", action="store_true", help="Persist downloaded price history")
    args = parser.parse_args(argv)
    paths = args.files or sorted(Path("data").glob("eMAKLER_historia_transakcji*.Csv"))
    try:
        transactions = filter_transactions(read_transactions(paths), args.symbol)
        with SessionLocal() as db:
            added, existed, failures = backfill(
                db,
                transactions,
                end=args.end or (warsaw_today() - timedelta(days=1)),
                commit=args.commit,
            )
    except (OSError, ValueError, SQLAlchemyError) as exc:
        print(f"Price backfill failed: {exc}", file=sys.stderr)
        return 1
    print("Committed" if args.commit else "Preview only; no price rows persisted.")
    print(f"new_price_rows: {added}")
    print(f"already_present: {existed}")
    print(f"symbols_without_history: {len(failures)}")
    for symbol, reason in sorted(failures.items()):
        print(f"  {symbol}: {reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())