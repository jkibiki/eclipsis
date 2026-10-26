import re

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from logging_config import get_logger
from instrument_logging import catalog_label
from models import WatchedInstrument, get_db
from schemas import (
    SYMBOL_PATTERN,
    WatchlistCreate,
    WatchlistItemResponse,
    WatchlistResponse,
    WatchlistUpdate,
)

router = APIRouter(prefix="/watchlist", tags=["watchlist"])
logger = get_logger("routes.watchlist")
SYMBOL_RE = re.compile(SYMBOL_PATTERN)


def _normalize_symbol(symbol: str) -> str:
    symbol = symbol.strip().upper()
    if len(symbol) > 20 or not SYMBOL_RE.fullmatch(symbol):
        raise HTTPException(status_code=422, detail="Invalid instrument symbol")
    return symbol


def _get_watched_instrument(db: Session, symbol: str) -> WatchedInstrument:
    symbol = _normalize_symbol(symbol)
    item = db.scalar(
        select(WatchedInstrument).where(WatchedInstrument.symbol == symbol)
    )
    if item is None:
        logger.debug("Watched instrument not found: symbol=%s", catalog_label(db, symbol))
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Watched instrument not found",
        )
    return item


@router.get("", response_model=WatchlistResponse)
def list_watchlist(db: Session = Depends(get_db)) -> WatchlistResponse:
    logger.debug("Listing watched instruments")
    items = list(
        db.scalars(select(WatchedInstrument).order_by(WatchedInstrument.symbol))
    )
    logger.debug("Listed watched instruments: count=%d", len(items))
    return WatchlistResponse(total=len(items), items=items)


@router.get("/{symbol:path}", response_model=WatchlistItemResponse)
def get_watchlist_item(
    symbol: str, db: Session = Depends(get_db)
) -> WatchedInstrument:
    item = _get_watched_instrument(db, symbol)
    logger.debug(
        "Fetching watched instrument: symbol=%s", catalog_label(db, item.symbol, item.name)
    )
    return item


@router.post(
    "",
    response_model=WatchlistItemResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_watchlist_item(
    payload: WatchlistCreate, db: Session = Depends(get_db)
) -> WatchedInstrument:
    label = catalog_label(db, payload.symbol, payload.name)
    logger.debug("Adding watched instrument: symbol=%s", label)
    if db.scalar(
        select(WatchedInstrument.id).where(
            WatchedInstrument.symbol == payload.symbol
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Instrument is already on the watchlist",
        )

    data = payload.model_dump()
    if data["asset_type"] is not None:
        data["asset_type"] = data["asset_type"].value
    item = WatchedInstrument(**data)
    db.add(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Instrument is already on the watchlist",
        ) from None
    db.refresh(item)
    logger.info(
        "Watched instrument added: id=%s symbol=%s",
        item.id,
        label,
        extra={"user_action": "watchlist.create"},
    )
    return item


@router.patch("/{symbol:path}", response_model=WatchlistItemResponse)
def update_watchlist_item(
    symbol: str,
    payload: WatchlistUpdate,
    db: Session = Depends(get_db),
) -> WatchedInstrument:
    symbol = _normalize_symbol(symbol)
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one field must be provided",
        )
    item = _get_watched_instrument(db, symbol)
    if "asset_type" in changes and changes["asset_type"] is not None:
        changes["asset_type"] = changes["asset_type"].value
    for field, value in changes.items():
        setattr(item, field, value)
    db.commit()
    db.refresh(item)
    label = catalog_label(db, item.symbol, item.name)
    logger.info(
        "Watched instrument updated: id=%s symbol=%s fields=%s",
        item.id,
        label,
        sorted(changes),
        extra={"user_action": "watchlist.update"},
    )
    return item


@router.delete("/{symbol:path}", status_code=status.HTTP_204_NO_CONTENT)
def delete_watchlist_item(symbol: str, db: Session = Depends(get_db)) -> Response:
    item = _get_watched_instrument(db, symbol)
    item_id = item.id
    label = catalog_label(db, item.symbol, item.name)
    db.delete(item)
    db.commit()
    logger.info(
        "Watched instrument removed: id=%s symbol=%s",
        item_id,
        label,
        extra={"user_action": "watchlist.delete"},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
