"""Local instrument labels for application logs (never provider requests)."""

import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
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


def catalog_names(db: Session, symbol: str | None = None) -> dict[str, str | None]:
    query = select(Instrument.symbol, Instrument.name)
    if symbol is not None:
        query = query.where(Instrument.symbol == symbol.strip().upper())
    try:
        connection = db.connection()
        # A failed optional lookup must not abort the caller's transaction.
        with connection.begin_nested():
            return dict(connection.execute(query).all())
    except SQLAlchemyError:
        return {}


def catalog_label(db: Session, symbol: str, name: str | None = None) -> str:
    if name and single_line(name):
        return instrument_label(symbol, name)
    name = catalog_names(db, symbol).get(symbol.strip().upper())
    return instrument_label(symbol, name)


@contextmanager
def instrument_log_context(symbol: str, name: str | None) -> Iterator[None]:
    """Pass known metadata through synchronous provider calls, without shared state."""
    token = _instrument_context.set((symbol, name))
    try:
        yield
    finally:
        _instrument_context.reset(token)
