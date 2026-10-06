from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from logging_config import get_logger
from models import WatchedInstrument, get_db
from schemas import WatchlistResponse

router = APIRouter(prefix="/watchlist", tags=["watchlist"])
logger = get_logger("routes.watchlist")


@router.get("", response_model=WatchlistResponse)
def list_watchlist(db: Session = Depends(get_db)) -> WatchlistResponse:
    logger.debug("Listing watched instruments")
    items = list(
        db.scalars(select(WatchedInstrument).order_by(WatchedInstrument.symbol))
    )
    logger.debug("Listed watched instruments: count=%d", len(items))
    return WatchlistResponse(total=len(items), items=items)
