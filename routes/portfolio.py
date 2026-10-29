from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from logging_config import get_logger
from instrument_logging import catalog_label
from models import Portfolio, Transaction, get_db
from prices.fx import ensure_fx_pairs
from services.fx_reports import (
    CurrencyReport, WeeklyResultsReport, currency_exposure, fx_impact, weekly_results,
)
from schemas import (
    PortfolioCreate,
    PortfolioListResponse,
    PortfolioResponse,
    PortfolioUpdate,
)

router = APIRouter(prefix="/portfolio", tags=["portfolio"])
logger = get_logger("routes.portfolio")


def _normalize_symbol(symbol: str) -> str:
    return symbol.strip().upper()


def _get_holding(db: Session, symbol: str) -> Portfolio:
    holding = db.scalar(
        select(Portfolio).where(Portfolio.symbol == _normalize_symbol(symbol))
    )
    if holding is None:
        logger.debug("Portfolio holding not found: symbol=%s", catalog_label(db, symbol))
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Portfolio holding not found",
        )
    return holding


@router.get("", response_model=PortfolioListResponse)
def list_portfolio(db: Session = Depends(get_db)) -> PortfolioListResponse:
    logger.debug("Listing portfolio holdings")
    items = list(db.scalars(select(Portfolio).order_by(Portfolio.symbol)))
    logger.debug("Listed portfolio holdings: count=%d", len(items))
    return PortfolioListResponse(total=len(items), items=items)


@router.get("/fx-impact", response_model=CurrencyReport)
def get_fx_impact(db: Session = Depends(get_db)) -> CurrencyReport:
    return fx_impact(db)


@router.get("/currency-exposure", response_model=CurrencyReport)
def get_currency_exposure(db: Session = Depends(get_db)) -> CurrencyReport:
    return currency_exposure(db)


@router.get("/results", response_model=WeeklyResultsReport)
def get_weekly_results(db: Session = Depends(get_db)) -> WeeklyResultsReport:
    return weekly_results(db)


@router.get("/{symbol}", response_model=PortfolioResponse)
def get_portfolio_holding(
    symbol: str, db: Session = Depends(get_db)
) -> Portfolio:
    logger.debug("Fetching portfolio holding: symbol=%s", catalog_label(db, symbol))
    return _get_holding(db, symbol)


@router.post(
    "",
    response_model=PortfolioResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_portfolio_holding(
    payload: PortfolioCreate, db: Session = Depends(get_db)
) -> Portfolio:
    label = catalog_label(db, payload.symbol)
    logger.debug("Creating portfolio holding: symbol=%s", label)
    if db.scalar(select(Portfolio.id).where(Portfolio.symbol == payload.symbol)):
        logger.warning(
            "Portfolio holding not created, symbol already exists: symbol=%s",
            label,
            extra={"user_action": "portfolio.create"},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Portfolio symbol already exists",
        )

    holding = Portfolio(**payload.model_dump())
    db.add(holding)
    try:
        ensure_fx_pairs(db, [holding.currency])
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning(
            "Portfolio holding not created, symbol already exists: symbol=%s",
            label,
            extra={"user_action": "portfolio.create"},
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Portfolio symbol already exists",
        ) from None
    db.refresh(holding)
    logger.info(
        "Portfolio holding created: id=%s symbol=%s",
        holding.id,
        label,
        extra={"user_action": "portfolio.create"},
    )
    return holding


@router.put("/{symbol}", response_model=PortfolioResponse)
def update_portfolio_holding(
    symbol: str,
    payload: PortfolioUpdate,
    db: Session = Depends(get_db),
) -> Portfolio:
    symbol = _normalize_symbol(symbol)
    label = catalog_label(db, symbol)
    logger.debug("Updating portfolio holding: symbol=%s", label)
    holding = _get_holding(db, symbol)
    holding.quantity = payload.quantity
    holding.avg_purchase_price = payload.avg_purchase_price
    if "notes" in payload.model_fields_set:
        holding.notes = payload.notes
    db.commit()
    db.refresh(holding)
    logger.info(
        "Portfolio holding updated: id=%s symbol=%s",
        holding.id,
        label,
        extra={"user_action": "portfolio.update"},
    )
    return holding


@router.delete("/{symbol}", status_code=status.HTTP_204_NO_CONTENT)
def delete_portfolio_holding(
    symbol: str, db: Session = Depends(get_db)
) -> Response:
    symbol = _normalize_symbol(symbol)
    label = catalog_label(db, symbol)
    logger.debug("Deleting portfolio holding: symbol=%s", label)
    holding = _get_holding(db, symbol)
    transaction_count = db.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(Transaction.portfolio_id == holding.id)
    )
    if transaction_count:
        logger.warning(
            "Portfolio holding not deleted, transaction history exists: "
            "id=%s symbol=%s",
            holding.id,
            label,
            extra={"user_action": "portfolio.delete"},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Holding cannot be deleted while transaction history exists",
        )

    holding_id = holding.id
    db.delete(holding)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.warning(
            "Portfolio holding not deleted, transaction history exists: "
            "id=%s symbol=%s",
            holding_id,
            label,
            extra={"user_action": "portfolio.delete"},
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Holding cannot be deleted while transaction history exists",
        ) from None
    logger.info(
        "Portfolio holding deleted: id=%s symbol=%s",
        holding_id,
        label,
        extra={"user_action": "portfolio.delete"},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
