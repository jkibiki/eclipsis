from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models import Portfolio, Transaction, get_db
from schemas import (
    PortfolioCreate,
    PortfolioListResponse,
    PortfolioResponse,
    PortfolioUpdate,
)

router = APIRouter(prefix="/portfolio", tags=["portfolio"])


def _normalize_symbol(symbol: str) -> str:
    return symbol.strip().upper()


def _get_holding(db: Session, symbol: str) -> Portfolio:
    holding = db.scalar(
        select(Portfolio).where(Portfolio.symbol == _normalize_symbol(symbol))
    )
    if holding is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Portfolio holding not found",
        )
    return holding


@router.get("", response_model=PortfolioListResponse)
def list_portfolio(db: Session = Depends(get_db)) -> PortfolioListResponse:
    items = list(db.scalars(select(Portfolio).order_by(Portfolio.symbol)))
    return PortfolioListResponse(total=len(items), items=items)


@router.get("/{symbol}", response_model=PortfolioResponse)
def get_portfolio_holding(
    symbol: str, db: Session = Depends(get_db)
) -> Portfolio:
    return _get_holding(db, symbol)


@router.post(
    "",
    response_model=PortfolioResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_portfolio_holding(
    payload: PortfolioCreate, db: Session = Depends(get_db)
) -> Portfolio:
    if db.scalar(select(Portfolio.id).where(Portfolio.symbol == payload.symbol)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Portfolio symbol already exists",
        )

    holding = Portfolio(**payload.model_dump())
    db.add(holding)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Portfolio symbol already exists",
        ) from None
    db.refresh(holding)
    return holding


@router.put("/{symbol}", response_model=PortfolioResponse)
def update_portfolio_holding(
    symbol: str,
    payload: PortfolioUpdate,
    db: Session = Depends(get_db),
) -> Portfolio:
    holding = _get_holding(db, symbol)
    holding.quantity = payload.quantity
    holding.avg_purchase_price = payload.avg_purchase_price
    if "notes" in payload.model_fields_set:
        holding.notes = payload.notes
    db.commit()
    db.refresh(holding)
    return holding


@router.delete("/{symbol}", status_code=status.HTTP_204_NO_CONTENT)
def delete_portfolio_holding(
    symbol: str, db: Session = Depends(get_db)
) -> Response:
    holding = _get_holding(db, symbol)
    transaction_count = db.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(Transaction.portfolio_id == holding.id)
    )
    if transaction_count:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Holding cannot be deleted while transaction history exists",
        )

    db.delete(holding)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Holding cannot be deleted while transaction history exists",
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
