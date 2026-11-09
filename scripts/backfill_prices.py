"""Backfill price/FX history by weekdays or weekly ledger boundaries.

Examples::

    python -m scripts.backfill_prices --weekly-ledger --dry-run
    python -m scripts.backfill_prices --weekly-ledger 20
    python -m scripts.backfill_prices --iso-week 41 --year 2026
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from models import Instrument, PortfolioLedgerEvent, PriceHistory, SessionLocal
from prices.fx import instrument_currencies
from prices.service import (
    get_base_currency, get_price_provider, refresh_prices, refresh_range,
    tracked_symbols,
)
from services.time_display import warsaw_today


def _monday(year: int, iso_week: int) -> date:
    return date.fromisocalendar(year, iso_week, 1)


def _monday_on_or_before(day: date) -> date:
    return day - timedelta(days=day.weekday())


def weekly_boundary_dates(
    as_of: date, end: date, weeks: int,
) -> tuple[date, list[date]]:
    if weeks < 1:
        raise ValueError("weeks must be at least one")
    if end > as_of:
        raise ValueError("end cannot be after as_of")
    current_monday = _monday_on_or_before(as_of)
    first_week = current_monday - timedelta(weeks=weeks - 1)
    first_friday = first_week - timedelta(days=3)
    dates = []
    day = first_friday
    while day <= end:
        dates.append(day)
        day += timedelta(days=7)
    return first_week, dates


def ledger_weekly_symbols(
    db, start: date, end: date, base_currency: str,
) -> tuple[list[str], list[str]]:
    events = list(db.scalars(
        select(PortfolioLedgerEvent).where(
            PortfolioLedgerEvent.event_type.in_(("BUY", "SELL"))
        ).order_by(PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id)
    ))
    balances: dict[str, Decimal] = defaultdict(Decimal)
    window_symbols = set()
    currencies_by_symbol: dict[str, set[str]] = defaultdict(set)
    for event in events:
        if event.quantity is None or event.currency is None:
            continue
        delta = Decimal(event.quantity)
        balances[event.symbol] += delta if event.event_type == "BUY" else -delta
        currencies_by_symbol[event.symbol].add(event.currency)
        if start <= event.occurred_at.date() <= end:
            window_symbols.add(event.symbol)

    assets = {
        symbol for symbol, quantity in balances.items() if quantity > 0
    } | window_symbols
    instruments = {
        instrument.symbol: instrument
        for instrument in db.scalars(
            select(Instrument).where(Instrument.symbol.in_(assets))
        )
    }
    currencies = {
        currency
        for symbol in assets
        for currency in currencies_by_symbol.get(symbol, ())
    }
    for symbol in assets:
        instrument = instruments.get(symbol)
        currencies.update(
            currency for currency in instrument_currencies(instrument)
            if currency
        )
        if instrument and instrument.currency:
            currencies.add(instrument.currency)

    fx_pairs = sorted(
        f"{currency}/PLN"
        for currency in currencies
        if currency != base_currency
    )
    return sorted(assets), fx_pairs


def missing_weekly_quotes(
    db, symbols: list[str], boundary_fridays: list[date],
) -> dict[date, list[str]]:
    if not symbols:
        return {day: [] for day in boundary_fridays}
    quote_days: dict[str, set[date]] = defaultdict(set)
    for row in db.scalars(
        select(PriceHistory).where(PriceHistory.symbol.in_(symbols))
    ):
        quote_days[row.symbol].add(row.trading_date or row.timestamp.date())
    missing = {}
    for friday in boundary_fridays:
        week_monday = friday - timedelta(days=4)
        missing[friday] = [
            symbol for symbol in symbols
            if not any(
                week_monday <= day <= friday
                for day in quote_days.get(symbol, ())
            )
        ]
    return missing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso-week", type=int, help="First ISO week to cover (weekday mode)")
    parser.add_argument("--year", type=int, help="ISO week-year for --iso-week")
    parser.add_argument(
        "--weekly-ledger", nargs="?", type=int, const=20, metavar="WEEKS",
        help="Backfill ledger weekly boundaries (default: last 20 weeks)",
    )
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=None,
        help="Last day inclusive (default: yesterday CET)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without API calls or writes")
    args = parser.parse_args(argv)
    end = args.end or (warsaw_today() - timedelta(days=1))
    base_currency = get_base_currency()
    if args.weekly_ledger is not None:
        if args.iso_week is not None or args.year is not None:
            parser.error("--weekly-ledger cannot be combined with --iso-week/--year")
        if args.weekly_ledger < 1:
            parser.error("--weekly-ledger must be at least one")
        as_of = end + timedelta(days=1)
        try:
            start, days = weekly_boundary_dates(as_of, end, args.weekly_ledger)
        except ValueError as exc:
            parser.error(str(exc))
        with SessionLocal() as db:
            assets, fx_pairs = ledger_weekly_symbols(db, start, end, base_currency)
            symbols = sorted(set(assets) | set(fx_pairs))
            missing = missing_weekly_quotes(db, symbols, days)
        request_slots = sum(len(items) for items in missing.values())
        print(
            f"Weekly ledger backfill plan: period={start.isoformat()}..{end.isoformat()} "
            f"Fridays={len(days)} assets={len(assets)} FX_pairs={len(fx_pairs)} "
            f"missing_quote_slots={request_slots}",
            flush=True,
        )
        for day, symbols_for_day in missing.items():
            if symbols_for_day:
                print(f"  {day.isoformat()}: {len(symbols_for_day)} missing", flush=True)
        if args.dry_run or request_slots == 0:
            return 0
        provider = get_price_provider()
        if provider is None:
            print("Price provider not configured", file=sys.stderr)
            return 1
        refreshed = failed = 0
        with SessionLocal() as db:
            for day, symbols_for_day in missing.items():
                if not symbols_for_day:
                    continue
                summary = refresh_prices(
                    db, provider, base_currency, symbols=symbols_for_day,
                    trading_date=day,
                )
                refreshed += len(summary.refreshed)
                failed += len(summary.failed)
                print(
                    f"  {day.isoformat()}: refreshed={len(summary.refreshed)} "
                    f"failed={len(summary.failed)}",
                    flush=True,
                )
                for failure in summary.failed[:3]:
                    print(f"    {failure.symbol}: {failure.reason}", flush=True)
    else:
        if args.iso_week is None or args.year is None:
            parser.error("Provide --weekly-ledger or both --iso-week and --year")
        start = _monday(args.year, args.iso_week) - timedelta(days=1)
        if end < start:
            print(f"Nothing to do: end {end} before start {start}", file=sys.stderr)
            return 2
        days = [
            start + timedelta(days=offset)
            for offset in range((end - start).days + 1)
            if (start + timedelta(days=offset)).weekday() < 5
        ]
        if args.dry_run:
            with SessionLocal() as db:
                print(
                    f"Weekday backfill plan: {start.isoformat()}..{end.isoformat()} "
                    f"days={len(days)} tracked_symbols={len(tracked_symbols(db))}",
                    flush=True,
                )
            return 0
        provider = get_price_provider()
        if provider is None:
            print("Price provider not configured", file=sys.stderr)
            return 1
        print(
            f"Backfill weekdays {start.isoformat()} → {end.isoformat()} "
            f"({len(days)} days, base {base_currency})",
            flush=True,
        )
        refreshed = failed = 0
        with SessionLocal() as db:
            for day in days:
                summary = refresh_range(db, provider, day, day, base_currency)[0]
                refreshed += len(summary.refreshed)
                failed += len(summary.failed)
                print(
                    f"  {day.isoformat()}: refreshed={len(summary.refreshed)} "
                    f"failed={len(summary.failed)}",
                    flush=True,
                )
                for failure in summary.failed[:3]:
                    print(f"    {failure.symbol}: {failure.reason}", flush=True)
    print(f"Done: quotes={refreshed}, failures={failed}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
