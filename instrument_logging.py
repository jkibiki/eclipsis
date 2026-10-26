"""Local instrument labels for application logs (never provider requests)."""

import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Instrument


_instrument_context: ContextVar[tuple[str, str | None] | None] = ContextVar(
    "log_instrument", default=None
)


def single_line(value: str) -> str:
    return " ".join(
        "".join(
            " " if unicodedata.category(char).startswith("C") else char
            for char in value
        ).split()
    )


def instrument_label(symbol: str, name: str | None = None) -> str:
    context = _instrument_context.get()
    if name is None and context is not None and context[0] == symbol:
        name = context[1]
    symbol = single_line(symbol)
    name = single_line(name or "")
    if not name or name.casefold() == symbol.casefold():
        return symbol
    return f"{symbol} ({name})"


def catalog_label(db: Session, symbol: str, name: str | None = None) -> str:
    if name and single_line(name):
        return instrument_label(symbol, name)
    name = db.scalar(
        select(Instrument.name).where(Instrument.symbol == symbol.strip().upper())
    )
    return instrument_label(symbol, name)


@contextmanager
def instrument_log_context(symbol: str, name: str | None) -> Iterator[None]:
    """Pass known metadata through synchronous provider calls, without shared state."""
    token = _instrument_context.set((symbol, name))
    try:
        yield
    finally:
        _instrument_context.reset(token)
