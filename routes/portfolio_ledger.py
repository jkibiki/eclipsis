from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import PortfolioLedgerEvent, get_db
from schemas import (
    LedgerEventCreate,
    LedgerEventListResponse,
    LedgerEventResponse,
    LedgerSummaryResponse,
)
from logging_config import get_logger
from services.portfolio_ledger import append_events, summarize_ledger

router = APIRouter(prefix="/portfolio-ledger", tags=["portfolio-ledger-v2"])
logger = get_logger("routes.portfolio_ledger")


def _ordered_events(db: Session, symbol: str | None = None) -> list[PortfolioLedgerEvent]:
    query = select(PortfolioLedgerEvent).order_by(
        PortfolioLedgerEvent.occurred_at, PortfolioLedgerEvent.id
    )
    if symbol is not None:
        query = query.where(PortfolioLedgerEvent.symbol == symbol.strip().upper())
    return list(db.scalars(query))


@router.get("/events", response_model=LedgerEventListResponse)
def list_ledger_events(
    symbol: str | None = None, db: Session = Depends(get_db)
) -> LedgerEventListResponse:
    items = _ordered_events(db, symbol)
    return LedgerEventListResponse(total=len(items), items=items)


@router.post(
    "/events",
    response_model=LedgerEventResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_ledger_event(
    payload: LedgerEventCreate, db: Session = Depends(get_db)
) -> PortfolioLedgerEvent:
    try:
        event = append_events(db, [payload])[0]
    except ValueError as exc:
        db.rollback()
        logger.warning("Ledger event rejected: %s", exc)
        raise HTTPException(
            status_code=409 if "oversells" in str(exc) else 422, detail=str(exc)
        ) from exc

    db.commit()
    db.refresh(event)
    logger.info("Ledger event created: id=%s symbol=%s", event.id, event.symbol)
    return event


@router.get("/summary", response_model=LedgerSummaryResponse)
def get_ledger_summary(db: Session = Depends(get_db)) -> LedgerSummaryResponse:
    return summarize_ledger(_ordered_events(db))
