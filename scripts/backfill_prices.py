"""Backfill portfolio/watchlist prices and FX rates for a date range.

Example (ISO week 41 2026 through yesterday CET)::

    python -m scripts.backfill_prices --iso-week 41 --year 2026
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta

from models import SessionLocal
from prices.service import get_base_currency, get_price_provider, refresh_range
from services.time_display import warsaw_today


def _monday(year: int, iso_week: int) -> date:
    return date.fromisocalendar(year, iso_week, 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso-week", type=int, required=True, help="First ISO week to cover")
    parser.add_argument("--year", type=int, required=True, help="ISO week-year for --iso-week")
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=None,
        help="Last day inclusive (default: yesterday CET)",
    )
    args = parser.parse_args(argv)
    # Prior Sunday before week start — weekly results compare Sunday→Sunday.
    start = _monday(args.year, args.iso_week) - timedelta(days=1)
    end = args.end or (warsaw_today() - timedelta(days=1))
    if end < start:
        print(f"Nothing to do: end {end} before start {start}", file=sys.stderr)
        return 2

    provider = get_price_provider()
    if provider is None:
        print("Price provider not configured", file=sys.stderr)
        return 1

    days = [
        start + timedelta(days=offset)
        for offset in range((end - start).days + 1)
        if (start + timedelta(days=offset)).weekday() < 5  # Mon–Fri; weekends use as-of
    ]
    print(
        f"Backfill weekdays {start.isoformat()} → {end.isoformat()} "
        f"({len(days)} days, base {get_base_currency()})",
        flush=True,
    )
    refreshed = failed = 0
    with SessionLocal() as db:
        for day in days:
            summary = refresh_range(db, provider, day, day, get_base_currency())[0]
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
