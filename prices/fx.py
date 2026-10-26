"""Currency overrides and persistent, network-free FX tracking."""

import re
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Instrument


def instrument_currencies(
    instrument: Instrument | None, fallback_currency: str | None = None,
) -> tuple[str | None, str | None]:
    """Return (economic, nominal), resolving legacy defaults at read time."""
    nominal = (
        getattr(instrument, "nominal_currency", None)
        or getattr(instrument, "currency", None)
        or fallback_currency
    )
    economic = getattr(instrument, "economic_currency", None) or nominal
    return economic, nominal


def _register_pairs(db: Session, pairs: Iterable[str]) -> list[str]:
    existing = set(db.scalars(select(Instrument.symbol)))
    existing.update(row.symbol for row in db.new if isinstance(row, Instrument))
    added = []
    for pair in sorted(set(pairs) - existing):
        _, quote_currency = pair.split("/")
        db.add(Instrument(
            symbol=pair, name=pair, asset_type="FOREX", currency=quote_currency,
        ))
        added.append(pair)
    db.flush()
    return added


def ensure_fx_pairs(db: Session, currencies: Iterable[str]) -> list[str]:
    """Register direct CCY/PLN pairs; the caller owns the transaction.

    EUR alternatives are registered by refresh only if a direct fetch fails.
    """
    normalized = {
        currency.strip().upper()
        for currency in currencies if isinstance(currency, str)
    }
    return _register_pairs(db, (
        f"{currency}/PLN"
        for currency in normalized
        if currency != "PLN" and re.fullmatch(r"[A-Z]{3}", currency)
    ))
