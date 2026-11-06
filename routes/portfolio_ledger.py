from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from models import PortfolioLedgerEvent, get_db
from schemas import (
    LedgerEventCreate,
    LedgerEventListResponse,
    LedgerEventResponse,
    LedgerSummaryResponse,
)
from prices.service import get_base_currency
from services.portfolio_ledger import summarize_ledger

router = APIRouter(prefix="/portfolio-ledger", tags=["portfolio-ledger-v2"])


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
    target_currency = get_base_currency()
    rate = payload.fx_rate_to_base
    if payload.currency == target_currency:
        rate = rate or 1
    elif rate is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"fx_rate_to_base is required when currency is not {target_currency}",
        )

    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:symbol))"),
            {"symbol": payload.symbol},
        )

    event = PortfolioLedgerEvent(
        **payload.model_dump(exclude={"fx_rate_to_base"}),
        fx_rate_to_base=rate,
    )
    db.add(event)
    db.flush()
    try:
        summarize_ledger(_ordered_events(db))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    db.commit()
    db.refresh(event)
    return event


@router.get("/summary", response_model=LedgerSummaryResponse)
def get_ledger_summary(db: Session = Depends(get_db)) -> LedgerSummaryResponse:
    return summarize_ledger(_ordered_events(db))
